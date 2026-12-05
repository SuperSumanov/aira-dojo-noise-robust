"""Predict answer spans for chaii with a local vLLM server.

Run one setting on a single data split, or combine existing predictions for
that split without contacting the model. Save predictions and metrics for both
modes; the labeled splits also report word-level Jaccard scores.
"""

import argparse
import csv
import json
import os
import random
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from statistics import mean
from urllib.request import ProxyHandler, Request, build_opener


COMPETITION = "chaii-hindi-and-tamil-question-answering"
INSTRUCTIONS = (
    "Answer the question using only the provided Wikipedia passage. Copy one contiguous "
    "span verbatim in the original language. Include all parts requested by the question, "
    "but omit surrounding explanation, introductory words, and unrelated details. "
    "Output only the answer, without quotes, labels, or Markdown."
)
BOUNDARY_INSTRUCTIONS = (
    " Read exactly what the question asks for. For a name, date, number, or place, return only "
    "the name, date, number, or place, with any unit explicitly needed to answer. For a question "
    "that asks how or why, return the shortest clause that answers it. Match the examples' level "
    "of detail. Keep the original spelling and punctuation inside the span."
)


# Data splits and example selection


def read_rows(path):
    """Read a chaii CSV in file order as a list of row dictionaries."""
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def article_split(rows, seed):
    """Split train rows into examples, tuning, and holdout by article text.

    Within each language, reserve about 10% of unique articles for each
    evaluation split. Questions about the same article stay together.
    """
    articles = defaultdict(set)
    for row in rows:
        articles[row["language"]].add(row["context"])
    rng = random.Random(seed)
    tuning, holdout = set(), set()
    for language, contexts in sorted(articles.items()):
        contexts = sorted(contexts)
        rng.shuffle(contexts)
        size = max(1, len(contexts) // 10)
        tuning.update((language, context) for context in contexts[:size])
        holdout.update((language, context) for context in contexts[size : 2 * size])
    partitions = {"examples": [], "tune": [], "holdout": []}
    for row in rows:
        key = (row["language"], row["context"])
        partition = "tune" if key in tuning else "holdout" if key in holdout else "examples"
        partitions[partition].append(row)
    return partitions


def examples_for(row, pool, shots, selection, seed):
    """Select examples in the same language, excluding the target article.

    Fixed selection uses a language-specific seed; similar selection ranks
    examples by the number of distinct question words they share.
    """
    eligible = [
        example for example in pool
        if example["language"] == row["language"] and example["context"] != row["context"]
    ]
    if selection == "fixed":
        return random.Random(f"{seed}:{row['language']}").sample(eligible, shots)
    question_words = set(re.findall(r"\S+", row["question"].casefold()))
    return sorted(
        eligible,
        key=lambda example: -len(question_words.intersection(example["question"].casefold().split())),
    )[:shots]


def char_ranker(pool):
    """Fit a character 2–4 gram TF-IDF index once and return its ranking function."""
    from sklearn.feature_extraction.text import TfidfVectorizer

    vectorizer = TfidfVectorizer(analyzer="char", ngram_range=(2, 4), sublinear_tf=True)
    matrix = vectorizer.fit_transform([row["question"] for row in pool])

    def rank(row, shots):
        """Rank eligible examples by question cosine similarity."""
        similarities = (matrix @ vectorizer.transform([row["question"]]).T).toarray().ravel()
        eligible = [index for index, example in enumerate(pool)
                    if example["language"] == row["language"] and example["context"] != row["context"]]
        return [pool[index] for index in sorted(eligible, key=lambda index: -similarities[index])[:shots]]

    return rank


# Prompt construction and model inference


def messages_for(row, examples, prompt="original"):
    """Build chat messages with answer-centered excerpts and a full target article."""
    def turn(passage, question):
        """Format one user message, optionally repeating the question upfront."""
        if prompt == "question-first":
            return {"role": "user", "content": f"Question: {question}\n\nPassage:\n{passage}\n\nQuestion: {question}"}
        return {"role": "user", "content": f"Passage:\n{passage}\n\nQuestion: {question}"}

    instructions = INSTRUCTIONS + (BOUNDARY_INSTRUCTIONS if prompt == "boundary" else "")
    messages = [{"role": "system", "content": instructions}]
    for example in examples:
        context = example["context"]
        start = int(example["answer_start"])
        answer = example["answer_text"]
        excerpt = context[max(0, start - 350) : start + len(answer) + 350]
        messages += [turn(excerpt, example["question"]), {"role": "assistant", "content": answer}]
    return [*messages, turn(row["context"], row["question"])]


def extract_answer(raw, context):
    """Strip answer wrappers and recover original whitespace when the span matches."""
    answer = raw.strip()
    if answer in context:
        return answer
    answer = re.sub(r"^(?:Answer|उत्तर|பதில்)\s*[:：]\s*", "", answer, flags=re.IGNORECASE)
    answer = answer.strip("\"'“”‘’`* \n")
    if answer in context:
        return answer
    match = re.search(r"\s+".join(map(re.escape, answer.split())), context) if answer else None
    return match[0] if match else answer


def predict(row, examples, args, cache):
    """Predict one row, reusing a cached response for an identical request.

    Keep the raw reply for inspection and leave the prediction blank if the
    model did not finish normally.
    """
    payload = {
        "model": args.model,
        "messages": messages_for(row, examples, args.prompt),
        "chat_template_kwargs": {"enable_thinking": False},
        "temperature": 0,
        "max_tokens": 192,
    }
    body = json.dumps(payload, ensure_ascii=False).encode()
    path = cache / f"{sha256(body).hexdigest()}.json"
    if path.exists():
        choice = json.loads(path.read_text(encoding="utf-8"))
    else:
        request = Request(
            f"{args.base_url.rstrip('/')}/chat/completions", data=body,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {os.environ['VLLM_API_KEY']}"},
        )
        with build_opener(ProxyHandler({})).open(request, timeout=300) as response:
            choice = json.load(response)["choices"][0]
        path.write_text(json.dumps(choice, ensure_ascii=False), encoding="utf-8")
    raw = choice["message"]["content"]
    answer = extract_answer(raw or "", row["context"]) if choice["finish_reason"] == "stop" else ""
    return {"id": row["id"], "PredictionString": answer, "raw": raw,
            "language": row["language"], "in_context": bool(answer and answer in row["context"]),
            "finish_reason": choice["finish_reason"],
            "examples": [example["id"] for example in examples]}


# Prediction comparison and output


def jaccard(prediction, answer):
    """Compare sets of lowercase whitespace-delimited words."""
    predicted = set(prediction.lower().split())
    target = set(answer.lower().split())
    return len(predicted & target) / len(predicted | target) if predicted or target else 0.0


def consensus(rows, paths):
    """Choose the candidate with the greatest total word overlap with the others.

    Prefer candidates found verbatim in the article. Break ties by input
    file order after checking that all inputs have the same row IDs in order.
    """
    variants = []
    for path in paths:
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        if [item["id"] for item in records] != [row["id"] for row in rows]:
            raise ValueError(f"Prediction IDs do not match: {path}")
        variants.append(records)
    predictions = []
    for candidates in zip(*variants, strict=True):
        grounded = [candidate for candidate in candidates if candidate["in_context"]]
        winner = max(grounded or candidates, key=lambda candidate: sum(
            jaccard(candidate["PredictionString"], other["PredictionString"]) for other in candidates
        ))
        predictions.append({**winner, "candidates": [item["PredictionString"] for item in candidates]})
    return predictions


def write_outputs(rows, predictions, args):
    """Write the submission, per-row details, and a summary for the selected split."""
    with (args.output_dir / "submission.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, ["id", "PredictionString"], extrasaction="ignore")
        writer.writeheader()
        writer.writerows(predictions)
    metrics = {"split": args.split, "rows": len(rows), "model": args.model, "seed": args.seed,
               "shots": args.shots, "selection": args.selection, "prompt": args.prompt,
               "in_context_rate": mean(prediction["in_context"] for prediction in predictions)}
    if args.ensemble:
        metrics["ensemble"] = [str(path) for path in args.ensemble]
    # Only the training-derived splits have answer labels available here.
    if args.split != "test":
        scores = defaultdict(list)
        for row, prediction in zip(rows, predictions, strict=True):
            score = jaccard(prediction["PredictionString"], row["answer_text"])
            scores[row["language"]].append(score)
            prediction.update(answer_text=row["answer_text"], jaccard=score)
        metrics["jaccard"] = mean(score for values in scores.values() for score in values)
        metrics["by_language"] = {language: {"jaccard": mean(values), "rows": len(values)}
                                  for language, values in scores.items()}
    (args.output_dir / "predictions.jsonl").write_text(
        "".join(json.dumps(prediction, ensure_ascii=False) + "\n" for prediction in predictions),
        encoding="utf-8",
    )
    report = json.dumps(metrics, ensure_ascii=False, indent=2)
    (args.output_dir / "metrics.json").write_text(report + "\n", encoding="utf-8")
    print(report, flush=True)


# Command-line entry point


def parse_args():
    """Parse the split, prediction settings, and optional ensemble inputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public-dir", type=Path,
                        default=Path("data/mlebench") / COMPETITION / "prepared/public")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--split", choices=("tune", "holdout", "test"), required=True)
    parser.add_argument("--shots", type=int, default=3)
    parser.add_argument("--selection", choices=("fixed", "similar", "char"), default="fixed")
    parser.add_argument("--prompt", choices=("original", "boundary", "question-first"), default="original")
    parser.add_argument("--ensemble", type=Path, nargs="+", help="Combine completed prediction JSONL files")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    parser.add_argument("--model", default="qwen3.8-27b")
    return parser.parse_args()


def main():
    """Load the requested split, obtain predictions, and write the run outputs."""
    args = parse_args()
    train = read_rows(args.public_dir / "train.csv")
    partitions = article_split(train, args.seed)

    # For the final test run, all public training rows can serve as examples.
    if args.split == "test":
        rows, pool = read_rows(args.public_dir / "test.csv"), train
    else:
        rows, pool = partitions[args.split], partitions["examples"]

    args.output_dir.mkdir(parents=True, exist_ok=True)
    if args.ensemble:
        predictions = consensus(rows, args.ensemble)
    else:
        cache = args.output_dir / "responses"
        cache.mkdir(exist_ok=True)
        rank = char_ranker(pool) if args.selection == "char" else None

        def predict_row(row):
            """Select examples and predict one question for the worker pool."""
            examples = rank(row, args.shots) if rank else examples_for(
                row, pool, args.shots, args.selection, args.seed
            )
            return predict(row, examples, args, cache)

        print(f"{args.split}: {len(rows)} rows, {args.shots} shots ({args.selection}, {args.prompt})", flush=True)
        with ThreadPoolExecutor(max_workers=args.workers) as workers:
            predictions = list(workers.map(predict_row, rows))

    write_outputs(rows, predictions, args)


if __name__ == "__main__":
    main()
