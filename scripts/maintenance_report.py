"""Weekly maintenance report: what needs a decision, what is newer, and what still works.

Runs in GitHub Actions (.github/workflows/maintenance.yml) and posts the report as a comment on the
"Weekly maintenance report" issue; GitHub emails it. What to do about each item, and what to look at
that this cannot see: docs/MAINTENANCE.md.

Reads only public data and this repository. Standard library only. Without --post nothing is written:
    GITHUB_TOKEN=$(gh auth token) python scripts/maintenance_report.py
Environment: GITHUB_TOKEN, optionally GITHUB_REPOSITORY and SCANS (the folder with trivy.json and
npm-audit.json from the workflow's scan job).
"""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = os.environ.get("GITHUB_REPOSITORY", "oleost/VisionState")
OWNER = REPO.split("/")[0]
ISSUE_TITLE = "Weekly maintenance report"
LABEL = "maintenance"
WEEK_DAYS = 8  # one report to the next, with room for a late start
# ESPHome test configurations that fail for a reason that is not ours. Remove one when it compiles again
# (the report says so).
KNOWN_ESPHOME_FAILURES = {"atom-voices3r": "upstream: esp-sr and esp-dl do not fit together"}

# Packages held at an older version on purpose (why: .github/dependabot.yml).
HELD = {"numpy"}


def http(url: str, token: str = "", data: dict | None = None, method: str | None = None) -> bytes:
    headers = {"User-Agent": "maintenance-report", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = None if data is None else json.dumps(data).encode()
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=30) as answer:
        return answer.read()


def get(url: str):
    return json.loads(http(url))


def gh(path: str, data: dict | None = None):
    return json.loads(http(f"https://api.github.com/{path}", os.environ.get("GITHUB_TOKEN", ""), data))


def key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def days_since(iso: str) -> float:
    then = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (datetime.datetime.now(datetime.UTC) - then).total_seconds() / 86400


def plain(text: str) -> str:
    """Someone else's text as code: no mention, no link, no markup."""
    return "`" + re.sub(r"[`\r\n|]", " ", text).strip()[:90] + "`"


def ref(number: int) -> str:
    """An issue number as code: a real link would leave a "mentioned" line in that issue every week."""
    return f"`#{number}`"


class Report:
    def __init__(self) -> None:
        self.actions: list[str] = []
        self.sections: list[tuple[str, list[str]]] = []

    def section(self, title: str, check: Callable[[], list[str]]) -> None:
        """One source that does not answer costs its own section, not the report."""
        try:
            lines = check()
        except Exception as err:  # noqa: BLE001
            self.actions.append(f"**{title}** could not be checked: {type(err).__name__}: {str(err)[:150]}")
            lines = ["Not checked."]
        self.sections.append((title, lines))

    def text(self) -> str:
        today = datetime.datetime.now(datetime.UTC)
        out = [f"## Maintenance report, {today:%d %b %Y}", "", "### Action needed", ""]
        out += [f"- [ ] {a}" for a in self.actions] or ["Nothing."]
        for title, lines in self.sections:
            out += ["", f"### {title}", "", *lines]
        where = f"https://github.com/{REPO}/blob/beta/docs/MAINTENANCE.md"
        return "\n".join([*out, "", f"_What to do about each item: [docs/MAINTENANCE.md]({where})._"])


# ---------- the checks ----------


def releases(report: Report) -> list[str]:
    found = gh(f"repos/{REPO}/releases?per_page=30")
    stable = next(r for r in found if not r["prerelease"] and re.fullmatch(r"v[\d.]+", r["tag_name"]))
    beta = next((r for r in found if r["prerelease"] and re.fullmatch(r"v[\d.]+b\d+", r["tag_name"])), None)
    ahead = gh(f"repos/{REPO}/compare/main...beta")["ahead_by"]
    lines = [f"- Stable: {stable['tag_name']}, {days_since(stable['published_at']):.0f} days old"]
    if beta:
        lines.append(f"- Beta: {beta['tag_name']}, {days_since(beta['published_at']):.0f} days old")
    lines.append(f"- Commits on `beta` that `main` does not have: {ahead}")
    for branch in ("main", "beta"):
        runs = gh(f"repos/{REPO}/actions/workflows/ci.yml/runs?branch={branch}&event=push&status=completed&per_page=1")
        run = runs["workflow_runs"][0]
        lines.append(f"- CI on `{branch}`: {run['conclusion']}, {days_since(run['created_at']):.0f} days ago")
        if run["conclusion"] not in ("success", "cancelled"):
            report.actions.append(f"CI on `{branch}` ended with {run['conclusion']}: {run['html_url']}")
    return lines


def trivy_findings(data: dict) -> dict[str, dict[str, str]]:
    """package -> its newest fix, the worst severity and the advisories."""
    found: dict[str, dict] = {}
    for result in data.get("Results") or []:
        for v in result.get("Vulnerabilities") or []:
            entry = found.setdefault(v["PkgName"], {"kind": result.get("Class", ""), "ids": set(), "severity": set()})
            entry["ids"].add(v["VulnerabilityID"])
            entry["severity"].add(v["Severity"])
            entry["installed"], entry["fixed"] = v["InstalledVersion"], v.get("FixedVersion", "?")
    order = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"]
    for entry in found.values():
        entry["severity"] = min(entry["severity"], key=order.index)
        entry["ids"] = ", ".join(sorted(entry["ids"]))
    return dict(sorted(found.items(), key=lambda kv: (order.index(kv[1]["severity"]), kv[0])))


def scans(report: Report) -> list[str]:
    folder = os.environ.get("SCANS")
    if not folder:
        return ["Not run here (the workflow's scan job makes them)."]
    findings = trivy_findings(json.loads((Path(folder) / "trivy.json").read_text(encoding="utf-8")))
    serious = {p: f for p, f in findings.items() if f["severity"] in ("CRITICAL", "HIGH")}
    system = [p for p, f in serious.items() if f["kind"] == "os-pkgs"]
    if system:
        report.actions.append(
            f"The stable image has {len(system)} Debian package(s) with a high or critical finding and a fix "
            f"({', '.join(system)}): a new release is built with the fixes."
        )
    for p in (p for p in serious if p not in system):
        report.actions.append(f"**{p}** in the stable image: {serious[p]['severity'].lower()}, fixed in {serious[p]['fixed']}.")
    lines = ["The published stable image (amd64), only findings that have a fix:", ""]
    if findings:
        lines += ["| Package | Installed | Fixed in | Severity | Advisories |", "| --- | --- | --- | --- | --- |"]
        lines += [
            f"| {p} | {f['installed']} | {f['fixed']} | {f['severity'].lower()} | {f['ids']} |" for p, f in findings.items()
        ]
    else:
        lines.append("None.")
    npm = json.loads((Path(folder) / "npm-audit.json").read_text(encoding="utf-8"))["metadata"]["vulnerabilities"]
    lines += ["", f"The UI's shipped packages on `beta` (npm audit): {npm['total']} finding(s)."]
    if npm["high"] + npm["critical"]:
        report.actions.append(f"npm audit: {npm['high'] + npm['critical']} high or critical finding(s) in the UI's packages.")
    return lines


def requirements(text: str) -> dict[str, str]:
    return dict(re.findall(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==(\S+)", text, re.MULTILINE))


def python_packages(report: Report) -> list[str]:
    pins = requirements((ROOT / "visionstate/backend/requirements.txt").read_text(encoding="utf-8"))
    behind = []
    for name, pin in pins.items():
        newest = get(f"https://pypi.org/pypi/{name}/json")["info"]["version"]
        if key(newest) > key(pin):
            behind.append(f"| {name} | {pin}{' (held on purpose)' if name in HELD else ''} | {newest} |")
    lines = [f"{len(pins) - len(behind)} of {len(pins)} pinned packages are the newest."]
    if behind:
        lines += ["", "| Package | We use | Newest |", "| --- | --- | --- |", *behind]
    return lines


def pull_requests(report: Report) -> list[str]:
    pulls = gh(f"repos/{REPO}/pulls?state=open&per_page=50")
    bots = [p for p in pulls if p["user"]["login"].startswith("dependabot")]
    others = [p for p in pulls if p not in bots and p["user"]["login"] != OWNER]
    if bots:
        report.actions.append("Dependabot pull request(s) to test and merge: " + ", ".join(ref(p["number"]) for p in bots))
    if others:
        report.actions.append("Pull request(s) from contributors: " + ", ".join(ref(p["number"]) for p in others))
    return [f"- {ref(p['number'])} {plain(p['title'])}, {days_since(p['created_at']):.0f} days old" for p in pulls] or ["None open."]


def home_assistant(report: Report) -> list[str]:
    newest = gh("repos/home-assistant/core/releases/latest")["tag_name"]
    month = ".".join(newest.split(".")[:2])
    came = days_since(gh(f"repos/home-assistant/core/releases/tags/{month}.0")["published_at"])
    if came < WEEK_DAYS:
        report.actions.append(f"Home Assistant {month} came out this week: update the test VM and run the checks.")
    beta = get("https://version.home-assistant.io/beta.json")["homeassistant"]["default"]
    lines = [f"- Newest: {newest} ({month}.0 came {came:.0f} days ago)"]
    if "b" in beta:
        lines.append(f"- In beta: {beta}")
        report.actions.append(f"Home Assistant {beta} is in beta: read its breaking changes for what we use.")
    return lines


def esphome_configs(jobs: list[dict]) -> dict[str, list[str]]:
    """configuration -> the ESPHome versions it fails with; jobs are named "compile (version, configuration)"."""
    failed: dict[str, list[str]] = {}
    for job in jobs:
        name = re.fullmatch(r"compile \(([^,]+), (.+)\)", job["name"])
        if name:
            failed.setdefault(name[2], [])
            if job["conclusion"] != "success":
                failed[name[2]].append(name[1])
    return failed


def esphome(report: Report) -> list[str]:
    newest = gh("repos/esphome/esphome/releases/latest")["tag_name"]
    path = f"repos/{REPO}/actions/workflows/esphome.yml/runs?event=schedule&status=completed&per_page=1"
    run = gh(path)["workflow_runs"][0]
    age = days_since(run["created_at"])
    configs = esphome_configs(gh(f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"])
    lines = [f"- Newest: {newest}", f"- Weekly build, {age:.0f} days ago: {len(configs)} configurations"]
    if age > WEEK_DAYS or not configs:
        report.actions.append("The weekly ESPHome build has not run.")
    for config, versions in configs.items():
        known = KNOWN_ESPHOME_FAILURES.get(config)
        if versions:
            lines.append(f"- {config} fails with {', '.join(versions)}" + (f" (known, {known})" if known else ""))
            if not known:
                report.actions.append(f"The firmware's **{config}** no longer compiles: {run['html_url']}")
        elif known:
            report.actions.append(f"**{config}** compiles again: remove it from `KNOWN_ESPHOME_FAILURES`.")
    return lines


def model_files(data) -> Iterator[tuple[str, int]]:
    """Every (URL, size) in a model registry, however deep."""
    if isinstance(data, dict):
        if isinstance(data.get("url"), str):
            yield data["url"], data.get("size", 0)
        for value in data.values():
            yield from model_files(value)
    elif isinstance(data, list):
        for value in data:
            yield from model_files(value)


def models(report: Report) -> list[str]:
    files = {}
    for registry in sorted((ROOT / "visionstate/backend/visionstate").glob("*.json")):
        files.update(model_files(json.loads(registry.read_text(encoding="utf-8"))))

    def problem_with(url: str, size: int) -> str:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "maintenance-report"}, method="HEAD")
            with urllib.request.urlopen(request, timeout=30) as answer:
                length = int(answer.headers.get("Content-Length") or 0)
            return f"is {length} bytes, not {size}" if size and length and length != size else ""
        except (urllib.error.URLError, TimeoutError) as err:
            return f"does not answer ({err})"

    with ThreadPoolExecutor(8) as pool:
        problems = dict(zip(files, pool.map(problem_with, files, files.values()), strict=True))
    bad = {url: problem for url, problem in problems.items() if problem}
    report.actions += [f"A model file {problem}: {url}" for url, problem in bad.items()]
    return [f"{len(files) - len(bad)} of {len(files)} model files can be downloaded."]


CONVERSATIONS = """query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) {
  issues(states: OPEN, first: 50, orderBy: {field: UPDATED_AT, direction: DESC}) { nodes {
    number title createdAt author { login } comments(last: 1) { nodes { createdAt author { login } } } } }
  discussions(states: OPEN, first: 50, orderBy: {field: UPDATED_AT, direction: DESC}) { nodes {
    number title createdAt author { login } comments(last: 20) { nodes { createdAt author { login }
      replies(last: 1) { nodes { createdAt author { login } } } } } } } } }"""


def last_word(thread: dict) -> tuple[str, str]:
    """(when, who) wrote last in an issue or a discussion."""
    said = [thread]
    for comment in thread["comments"]["nodes"]:
        said += [comment, *comment.get("replies", {}).get("nodes", [])]
    last = max(said, key=lambda c: c["createdAt"])
    return last["createdAt"], (last["author"] or {}).get("login", "ghost")


def conversations(report: Report) -> list[str]:
    owner, name = REPO.split("/")
    answer = gh("graphql", {"query": CONVERSATIONS, "variables": {"owner": owner, "name": name}})
    if answer.get("errors"):
        raise RuntimeError(answer["errors"][0]["message"])
    lines = []
    for kind in ("issues", "discussions"):
        for thread in answer["data"]["repository"][kind]["nodes"]:
            when, who = last_word(thread)
            if who != OWNER and not who.startswith("github-actions"):
                what = kind.removesuffix("s")
                lines.append(f"- {what} {ref(thread['number'])} {plain(thread['title'])}, {days_since(when):.0f} days ago")
    return ["Open, and the last word is not the maintainer's:", "", *lines] if lines else ["Nothing waits."]


CHECKS = {
    "Conversations": conversations,
    "Pull requests": pull_requests,
    "Releases": releases,
    "Known vulnerabilities": scans,
    "Python packages": python_packages,
    "Home Assistant": home_assistant,
    "ESPHome firmware": esphome,
    "Model downloads": models,
}


def build() -> str:
    report = Report()
    for title, check in CHECKS.items():
        report.section(title, lambda check=check: check(report))
    return report.text()


def post(text: str) -> None:
    issues = gh(f"repos/{REPO}/issues?state=open&labels={LABEL}&per_page=20")
    issue = next((i for i in issues if i["title"] == ISSUE_TITLE), None)
    if issue is None:
        body = "One comment a week from `.github/workflows/maintenance.yml`: what the maintainer has to look at. Keep this issue open."
        issue = gh(f"repos/{REPO}/issues", {"title": ISSUE_TITLE, "labels": [LABEL], "body": body})
    print("posted:", gh(f"repos/{REPO}/issues/{issue['number']}/comments", {"body": text})["html_url"])


if __name__ == "__main__":
    text = build()
    print(text)
    if "--post" in sys.argv:
        post(text)
