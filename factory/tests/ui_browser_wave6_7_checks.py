"""Wave 6.7 Playwright browser checks: free cloud reviewer presets, multi-provider CRUD, failover default."""

from __future__ import annotations

import json
import stat

import pytest
from playwright.sync_api import expect

from factory.tests.ui_browser_harness import UiSession

EXPECTED_PRESETS = (
    ("groq", "Groq (Free)", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b"),
    ("openrouter", "OpenRouter (Free Router)", "https://openrouter.ai/api/v1", "openrouter/free"),
    ("github-models", "GitHub Models (Free)", "https://models.inference.ai.azure.com", "gpt-4o"),
    ("mistral", "Mistral (Experiment)", "https://api.mistral.ai/v1", "codestral-latest"),
)


def verify_wave6_7_presets_and_reviewer_safety_net(
    ui_session: UiSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify one-click free cloud reviewer presets, multi-provider masking, and local-qwen4 safety net."""
    page = ui_session.page
    monkeypatch.setattr("factory.model_discovery.fetch_endpoint_models", lambda *_a, **_k: [])
    monkeypatch.setattr("factory.opencode_config.probe_local_context_limit", lambda *_a, **_k: 65536)

    page.locator("#connections-btn").click()
    dlg = page.locator("#connections-dialog")
    expect(dlg).to_be_visible()

    for idx, (pid, name, base_url, default_model) in enumerate(EXPECTED_PRESETS):
        btn = dlg.locator(f'#conn-presets button[data-preset="{pid}"]')
        expect(btn).to_be_visible()
        btn.click()
        row = dlg.locator("#conn-cloud-list .conn-cloud-row").nth(idx)
        expect(row.locator(".conn-cloud-name")).to_have_value(name)
        expect(row.locator(".conn-cloud-url")).to_have_value(base_url)
        expect(row.locator(".conn-cloud-model")).to_have_value(default_model)
        row.locator(".conn-cloud-key").fill(f"secret-key-{idx}999")

    with page.expect_response(lambda r: r.url.endswith("/api/providers") and r.request.method == "POST") as save_resp:
        dlg.locator("#conn-save-btn").click()
    assert save_resp.value.status == 200
    saved_pub = save_resp.value.json()
    assert len(saved_pub["cloud"]) == 4
    for idx, row_pub in enumerate(saved_pub["cloud"]):
        assert row_pub["api_key"] == f"••••{idx}999"
    assert "secret-key" not in json.dumps(saved_pub)

    gen_path = ui_session.board_root / "meta" / "opencode.generated.json"
    assert gen_path.is_file()
    assert stat.S_IMODE(gen_path.stat().st_mode) == 0o600
    gen_data = json.loads(gen_path.read_text(encoding="utf-8"))
    assert set(gen_data["providers"]).issuperset({"litellm", "groq", "openrouter", "github-models", "mistral"})

    dlg.locator("#conn-close-btn").click()
    expect(dlg).to_be_hidden()

    # Verify suggested cloud models appear in Cauldron Reviewer dropdown and default Local Safety Net is local-qwen4-35b-a3b
    page.locator('button.tab[data-tab="cauldron"]').click()
    cauldron = page.frame_locator("#frame-cauldron")
    expect(cauldron.locator('#model-reviewer option[value="openai/gpt-oss-120b"]')).to_be_attached(timeout=6000)
    expect(cauldron.locator('#model-reviewer option[value="openrouter/free"]')).to_be_attached(timeout=6000)

    cauldron.locator("#failover-btn-reviewer").click()
    pop = cauldron.locator("#failover-popover")
    expect(pop).to_be_visible()
    expect(pop.locator("#failover-local-model")).to_have_value("local-qwen4-35b-a3b")
    pop.locator("#failover-close-btn").click()
    expect(pop).to_be_hidden()
    ui_session.check()
