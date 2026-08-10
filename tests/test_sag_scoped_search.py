from services.sag_retrieval.scoped_search import authorized_id_filter


def test_authorized_id_filter_is_exact_and_deduplicated():
    assert authorized_id_filter(["id-a", "id-b", "id-a", ""]) == {
        "terms": {"_id": ["id-a", "id-b"]}
    }
