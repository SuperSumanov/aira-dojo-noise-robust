"""Prospective shared article identity; does not infer semantic equivalence."""
import hashlib
import unicodedata

def article_text(text):
    if not isinstance(text,str):raise TypeError('article_must_be_text')
    return ' '.join(unicodedata.normalize('NFKC',text).split())

def article_key(text):
    return hashlib.sha256(article_text(text).encode('utf-8')).hexdigest()

def eligible_pool(pool,query):
    key=article_key(query['context'])
    keys={p['context']:article_key(p['context'])for p in pool}
    return [p for p in pool if keys[p['context']]!=key]
