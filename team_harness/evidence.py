"""Bounded local passage retrieval with source references."""
import hashlib
import re
import sqlite3
import unicodedata


def terms(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    for alias, full in (("营收", "营业收入"), ("报错", "错误"), ("异常信息", "错误信息"),
                        ("统计", "汇总"), ("出处", "来源")):
        text = text.replace(alias, full)
    words = set(re.findall(r"[a-z0-9_]+", text))
    for phrase in re.findall(r"[一-鿿]+", text):
        words.update(phrase[i:i+2] for i in range(len(phrase)-1))
    return words - {"什么", "哪个", "哪里", "怎么", "请问", "如何", "的是", "来自", "来源"}


def retrieve(question, documents):
    query = terms(question)
    anchors = {term for term in query if term.isascii() and not term.isdigit()}
    found = []
    for source, text in documents:
        digest = hashlib.sha256(text.encode()).hexdigest()
        for index, line in enumerate(text.splitlines(), 1):
            for start in range(0, len(line), 450):
                snippet = line[start:start+500].strip()
                common = query & terms(snippet)
                if not common or (anchors and not anchors & terms(source + " " + snippet)):
                    continue
                score = len(common) + 2 * len(common & anchors)
                found.append((score, {"source": source, "line": index, "excerpt": snippet, "sha256": digest}))
    found.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in found[:5]]


def record_gap(path, scope, question, reason):
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS gaps (
            scope TEXT, question TEXT, reason TEXT, hits INTEGER, last_seen TEXT,
            PRIMARY KEY(scope, question, reason))""")
        db.execute("""INSERT INTO gaps VALUES (?,?,?,1,CURRENT_TIMESTAMP)
            ON CONFLICT(scope,question,reason) DO UPDATE SET hits=hits+1,last_seen=CURRENT_TIMESTAMP""",
                   (scope, question, reason))
