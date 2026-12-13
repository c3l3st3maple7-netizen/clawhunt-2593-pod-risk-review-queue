"""Safety / privacy checks for the delivery.

The order forbids real personal or company data and outbound sending from this
module, so these tests scan the shipped samples and docs for contact details,
credentials and outbound network use.
"""
from __future__ import annotations

import re
from pathlib import Path

from app.main import RISK_TYPES, STATUSES

ROOT = Path(__file__).resolve().parent.parent

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_CN = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
PHONE_INTL = re.compile(r"\+\d{1,3}[ -]?\d{2,4}[ -]?\d{3,4}[ -]?\d{4}")
KR_RRN = re.compile(r"(?<!\d)\d{6}-[1-4]\d{6}(?!\d)")
SECRETS = (
    "AKIA",
    "ghp_",
    "github_pat_",
    "BEGIN RSA PRIVATE KEY",
    "BEGIN OPENSSH PRIVATE KEY",
    "sk-live",
    "xoxb-",
)


def scanned_files() -> list[Path]:
    files = [ROOT / "README.md", ROOT / "samples" / "episode-sample.md", ROOT / "samples" / "risk-flags-sample.json"]
    files.extend(sorted((ROOT / "docs").glob("*.md")))
    return [path for path in files if path.is_file()]


def test_samples_and_docs_contain_no_real_contact_details() -> None:
    for path in scanned_files():
        text = path.read_text(encoding="utf-8")
        assert not EMAIL.search(text), f"email in {path.name}"
        assert not PHONE_CN.search(text), f"CN mobile number in {path.name}"
        assert not PHONE_INTL.search(text), f"international phone in {path.name}"
        assert not KR_RRN.search(text), f"resident number in {path.name}"


def test_samples_and_docs_contain_no_credentials() -> None:
    for path in scanned_files():
        text = path.read_text(encoding="utf-8")
        for marker in SECRETS:
            assert marker not in text, f"{marker} in {path.name}"


def test_app_never_sends_anything_outbound() -> None:
    source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    for forbidden in ("httpx", "requests", "urllib", "socket", "aiohttp", "smtplib"):
        assert forbidden not in source, forbidden


def test_enum_vocabularies_match_the_work_order() -> None:
    assert {"third_party_info", "undisclosed_business_data", "unauthorized_brand", "other"} == RISK_TYPES
    assert {"open", "removed", "authorized", "false_positive"} == STATUSES


def test_readme_states_data_handling_and_queue_only_rule() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for phrase in ("虚构", "不对外发送", "不自动删改"):
        assert phrase in readme, phrase
