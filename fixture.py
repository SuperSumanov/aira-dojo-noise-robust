"""Deterministic, observation-driven actor. Not a language model or tokenizer."""
import json

from ledger import check, encoded
from training import PARENT


def receipt_note(receipt):
    return (f"Trial {receipt['ordinal']} ({receipt['program'][:12]}): "
            f"{receipt['status']}, score={receipt['score']}, {receipt['output']}")


class RuleActor:
    synthetic = True
    identity = "rule-fixture-utf8-v1"

    def count(self, messages, left):
        return len(encoded(messages))

    def generate(self, role, payload, left):
        messages = payload["messages"]
        prompt = list(encoded(messages))
        action = self.choose(role, messages)
        response = encoded(action)
        return dict(status="ok", sent=True, drained=True, prompt_ids=prompt,
                    response_ids=list(response), text=response.decode(), stop="stop",
                    logprobs=None)

    def choose(self, role, messages):
        compact = role == "compact"
        state = json.loads(messages[-2 if compact else -1]["content"])
        last = state["last"]
        check(last["status"] == "ok" and last["output"], "fixture requires measured feedback")
        if compact:
            check(json.loads(messages[-3]["content"]) == last and last["ordinal"] == 1,
                  "missing first receipt")
            return dict(tool="compact", args=dict(summary=receipt_note(last) +
                        ". Linear fit saved. Check notes and add the square term."))

        second = state["window"] == 2
        if second:
            hand = json.loads(messages[2]["content"])
            check(receipt_note(last) in hand["summary"], "lost feedback across Compact")
        prior = [json.loads(m["content"]) for m in messages if m["role"] == "assistant"]
        if not prior:
            command = "git cat-file -p refs/workspace/parent" if second else "git status --short"
            return dict(tool="bash", args=dict(command=command))

        observation = json.loads(messages[-2]["content"])
        check(observation["status"] == "ok" and observation["version"] == state["version"],
              "unexpected tool failure or stale observation")
        previous = prior[-1]
        command = previous["args"]["command"]
        if previous["tool"] == "bash":
            if second:
                check(observation["result"].strip() == PARENT.strip(), "Git parent lost")
                args = dict(command="view", path="notes.md")
            else:
                check("solution.py" in observation["result"], "no Git working file")
                args = dict(command="create", path="notes.md",
                            file_text=receipt_note(last) + "\nTry a linear feature.\n")
        elif command == "view":
            check("linear feature" in observation["result"], "notes lost on resume")
            args = dict(command="insert", path="notes.md", insert_line=2,
                        new_str=receipt_note(last))
        elif command in ("create", "insert"):
            args = dict(command="str_replace", path="solution.py",
                        old_str="(1.0, x)" if second else "(1.0,)",
                        new_str="(1.0, x, x*x)" if second else "(1.0, x)")
        else:
            check(command == "str_replace", "unexpected previous action")
            return dict(tool="train_eval", args={})
        return dict(tool="text_editor", args=args)
