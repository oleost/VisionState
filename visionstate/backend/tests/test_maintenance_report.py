"""The weekly maintenance report (scripts/maintenance_report.py): what it makes of the answers it gets."""

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "maintenance_report.py"

pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="no repository checkout")


@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location("maintenance_report", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_source_that_fails_costs_its_section_only(script):
    report = script.Report()
    report.section("Broken", lambda: [][0])
    report.section("Fine", lambda: ["all well"])
    text = report.text()
    assert "- [ ] **Broken** could not be checked: IndexError" in text
    assert "all well" in text


def test_nobody_is_mentioned_and_no_thread_is_linked(script):
    assert script.plain("ping `@someone` #12\nnext") == "`ping  @someone  #12 next`"
    assert script.ref(86) == "`#86`"


def test_the_last_word_counts_replies_too(script):
    def said(when, who, **more):
        return {"createdAt": when, "author": {"login": who}, **more}

    reply = {"replies": {"nodes": [said("2026-01-05T00:00:00Z", "visitor")]}}
    comments = [said("2026-01-02T00:00:00Z", "oleost", **reply), said("2026-01-03T00:00:00Z", "oleost")]
    thread = said("2026-01-01T00:00:00Z", "visitor", comments={"nodes": comments})
    assert script.last_word(thread) == ("2026-01-05T00:00:00Z", "visitor")
    gone = {"createdAt": "2026-01-01T00:00:00Z", "author": None, "comments": {"nodes": []}}
    assert script.last_word(gone)[1] == "ghost"


def test_every_downloadable_model_is_found(script):
    folder = REPO / "visionstate" / "backend" / "visionstate"
    for name in ("backbones", "detectors", "readers", "faces", "plates", "sounds"):
        text = (folder / f"{name}.json").read_text(encoding="utf-8")
        assert len(list(script.model_files(json.loads(text)))) == text.count('"url"') > 0, name


def test_held_and_known_names_exist(script):
    pins = script.requirements((REPO / "visionstate/backend/requirements.txt").read_text(encoding="utf-8"))
    assert "uvicorn" in pins and script.HELD <= set(pins)
    for config in script.KNOWN_ESPHOME_FAILURES:
        assert (REPO / "esphome" / "tests" / f"{config}.yaml").exists()


def test_firmware_configurations_by_esphome_version(script):
    jobs = [
        {"name": "compile (2026.10.2, voice-pe)", "conclusion": "success"},
        {"name": "compile (latest, voice-pe)", "conclusion": "failure"},
        {"name": "compile (latest, esp32cam-camera)", "conclusion": "success"},
    ]
    assert script.esphome_configs(jobs) == {"voice-pe": ["latest"], "esp32cam-camera": []}


def test_scans_ask_for_what_is_serious(script, tmp_path, monkeypatch):
    def finding(package, severity, number):
        return {
            "PkgName": package,
            "Severity": severity,
            "VulnerabilityID": f"CVE-{number}",
            "InstalledVersion": "1",
            "FixedVersion": "2",
        }

    system = [finding("openssl", "MEDIUM", 1), finding("openssl", "HIGH", 2), finding("zlib", "MEDIUM", 3)]
    results = [
        {"Class": "os-pkgs", "Vulnerabilities": system},
        {"Class": "lang-pkgs", "Vulnerabilities": [finding("pillow", "CRITICAL", 4)]},
        {"Class": "lang-pkgs"},
    ]
    (tmp_path / "trivy.json").write_text(json.dumps({"Results": results}), encoding="utf-8")
    counts = {"metadata": {"vulnerabilities": {"high": 0, "critical": 0, "total": 1}}}
    (tmp_path / "npm-audit.json").write_text(json.dumps(counts), encoding="utf-8")
    monkeypatch.setenv("SCANS", str(tmp_path))
    report = script.Report()
    lines = "\n".join(script.scans(report))
    assert len(report.actions) == 2
    assert "1 Debian package(s)" in report.actions[0] and "openssl" in report.actions[0]
    assert "**pillow** in the stable image: critical, fixed in 2" in report.actions[1]
    assert "| openssl | 1 | 2 | high | CVE-1, CVE-2 |" in lines and "zlib" in lines
