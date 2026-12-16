from backend.services.sunoapi_org_client import SunoApiOrgClient


def test_sunoapi_map_success():
    assert SunoApiOrgClient._map_state("success") == "success"


def test_sunoapi_map_pending():
    assert SunoApiOrgClient._map_state("first_success") == "generating"
    assert SunoApiOrgClient._map_state("pending") == "generating"


def test_sunoapi_map_sensitive():
    assert SunoApiOrgClient._map_state("sensitive_word_error") == "failed"


def test_sunoapi_normalize_model():
    assert SunoApiOrgClient._normalize_model("V6_1") == "V6_1"
    assert SunoApiOrgClient._normalize_model("v6.1") == "V6_1"
    assert SunoApiOrgClient._normalize_model("V6_1_WILD") == "V6_1_WILD"
    assert SunoApiOrgClient._normalize_model("v6.1-wild") == "V6_1_WILD"
    assert SunoApiOrgClient._normalize_model("V6") == "V6"
    assert SunoApiOrgClient._normalize_model("v6") == "V6"
    assert SunoApiOrgClient._normalize_model("V5_5") == "V5_5"
    assert SunoApiOrgClient._normalize_model("v5.5") == "V5_5"
    assert SunoApiOrgClient._normalize_model("unknown") == "V6_1"


def test_sunoapi_uses_v6_1_while_apipass_stays_on_v6(monkeypatch):
    from types import SimpleNamespace

    import backend.services.apipass_client as apipass_mod
    import backend.services.sunoapi_org_client as suno_mod
    from backend.models import ProductionPlan

    captured: dict = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        if "sunoapi" in url:
            captured["suno"] = json
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"code": 200, "data": {"taskId": "task-suno-1"}},
            )
        captured["apipass"] = json
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"code": 200, "data": {"taskId": "task-apipass-1"}},
        )

    monkeypatch.setattr(suno_mod, "SUNOAPI_ORG_API_KEY", "test-key")
    monkeypatch.setattr(apipass_mod, "APIPASS_API_KEY", "test-key")
    monkeypatch.setattr(suno_mod.requests, "post", fake_post)

    plan = ProductionPlan()
    SunoApiOrgClient().create_task(
        lyrics="[Verse]\nПривет, мир",
        style="Russian pop, warm vocals",
        title="Привет",
        plan=plan,
    )
    apipass_mod.ApiPassClient().create_task(
        lyrics="[Verse]\nПривет, мир",
        style="Russian pop, warm vocals",
        title="Привет",
        plan=plan,
    )

    assert captured["suno"]["model"] == "V6_1"
    assert captured["apipass"]["input"]["model_version"] == "V6"

    # Даже если в плане явно указана V6_1, ApiPass остаётся на V6.
    apipass_mod.ApiPassClient().create_task(
        lyrics="[Verse]\nПривет, мир",
        style="Russian pop, warm vocals",
        title="Привет",
        plan=ProductionPlan(model_version="V6_1"),
    )
    assert captured["apipass"]["input"]["model_version"] == "V6"