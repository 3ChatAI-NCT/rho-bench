"""Beauty knowledge search counts tokens with the bundled vocabulary: no download, even on a cold cache."""

import socket

import pytest

from rho_bench.infrastructure.models import context
from rho_bench.scenes.beauty.knowledge import KnowledgeRetriever


@pytest.fixture
def offline(tmp_path, monkeypatch):
    def refused(*args, **kwargs):
        raise OSError("network access is not allowed in this test")

    monkeypatch.setattr(socket, "create_connection", refused)
    monkeypatch.setattr(socket.socket, "connect", refused)
    # 空缓存目录：若仍走 tiktoken 的下载逻辑，这里必然失败。
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path / "empty-cache"))
    context.bundled_encoding.cache_clear()
    yield
    context.bundled_encoding.cache_clear()


def test_bundled_vocabulary_matches_tiktoken_offline(offline):
    encoding = context.bundled_encoding("o200k_base")
    assert encoding.name == "o200k_base"
    # 与联网时 tiktoken.get_encoding("o200k_base") 的结果一致。
    assert encoding.encode("Moisturizer for dry skin, 50 ml") == [
        24399,
        421,
        330,
        4492,
        395,
        9952,
        7987,
        11,
        220,
        1434,
        17387,
    ]


def test_knowledge_search_runs_offline(offline):
    class Selector:
        def structured(self, role, model, system, payload, schema, extra_validator=None):
            selected = {
                "matches": [
                    {"passage_id": payload["passages"][0]["passage_id"], "score": 0.9, "reason": "fixture"}
                ]
            }
            extra_validator(selected)
            return selected

    knowledge = {
        "Product guide": {
            "document_id": "guide",
            "text_hash": "h",
            "blocks": [{"location": "usage", "text": "Apply the serum twice a day after cleansing.\n" * 40}],
        }
    }
    answer = KnowledgeRetriever(knowledge, Selector(), "fixture").search("How do I use the serum?")
    assert answer["status"] == "success" and "serum" in answer["data"]["results"][0]["text"]
