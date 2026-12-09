"""Configuration dataclasses."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional

BASE_URL = "https://services.ecourts.gov.in/ecourtindia_v6/"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0.0.0 Safari/537.36")

COMPLETE = "complete"
CASE_HEARINGS = "case_hearings"
FINAL_JUDGMENTS = "final_judgments"
CUSTOM_PREFIX = "custom:"
CAPTURE_SECTIONS = (
    "hearings", "other_orders", "final_orders_and_judgments", "parties", "acts",
    "interim_applications", "ack", "processes", "main_matters", "extra_sections",
)


@dataclass(frozen=True)
class CaptureScope:
    label: str
    excluded: tuple[str, ...] = ()


SCRAPE_MODES = {
    COMPLETE: CaptureScope("Complete Case Data"),
    CASE_HEARINGS: CaptureScope("Case Information & Hearing Details Only",
                                ("orders", "interim_applications", "ack", "processes", "main_matters", "extra_sections")),
    FINAL_JUDGMENTS: CaptureScope("Final Orders & Judgments Only",
                                  ("hearings", "parties", "acts", "interim_orders", "interim_applications",
                                   "ack", "processes", "main_matters", "extra_sections")),
}


def capture_scope(mode: str) -> CaptureScope:
    if mode in SCRAPE_MODES:
        return SCRAPE_MODES[mode]
    selected = set(mode.removeprefix(CUSTOM_PREFIX).split(","))
    excluded = [section for section in CAPTURE_SECTIONS if section not in selected]
    if {"other_orders", "final_orders_and_judgments"}.isdisjoint(selected):
        excluded.append("orders")
    if "hearings" in excluded:
        excluded.append("hearing_proceedings")
    return CaptureScope("Selected Case Data", tuple(excluded))


def selection_mode(sections: list[str]) -> str:
    if (not isinstance(sections, list) or not sections
            or any(not isinstance(section, str) or section not in CAPTURE_SECTIONS for section in sections)
            or len(set(sections)) != len(sections)):
        raise ValueError("Select at least one valid case data option.")
    if len(sections) == len(CAPTURE_SECTIONS):
        return COMPLETE
    return CUSTOM_PREFIX + ",".join(section for section in CAPTURE_SECTIONS if section in sections)


@dataclass
class Location:
    """Court complex the session is bound to (set_data) and searched."""
    state_code: str = "3"
    dist_code: str = "20"
    complex_code: str = "1030135"
    est_code: str = "3"
    differ_mast_est: str = "Y"


@dataclass
class SearchSpec:
    case_type: str = "23^3"
    year: str = "2023"
    status: str = "Disposed"          # Disposed | Pending | Both


@dataclass
class Config:
    base_url: str = BASE_URL
    user_agent: str = USER_AGENT
    connect_timeout: float = 10.0
    read_timeout: float = 40.0
    max_retries: int = 5              # transport / 5xx / 429 retries per request
    backoff_base: float = 0.6
    backoff_max: float = 20.0
    max_recover: int = 3              # re-handshakes per call before giving up
    handshake_attempts: int = 4
    max_rps: float = 1.0              # global ceiling across ALL workers (safe default)
    start_rps: float = 1.0            # initial rate when auto_tune is on
    auto_tune: bool = False
    tune_step: float = 0.25
    tune_interval: float = 60.0
    workers: int = 1
    captcha_attempts: int = 10
    captcha_length: int = 6
    case_retries: int = 2             # extra passes over failed cases
    follow_main_matters: bool = False
    fetch_pdfs: bool = True
    store_raw: bool = True
    resume: bool = False
    limit: Optional[int] = None
    breaker_window: int = 20
    breaker_threshold: float = 0.5
    breaker_cooldown: float = 8.0
    block_cooldown_base: float = 90.0   # BlockGuard: first cooldown, doubles per consecutive block
    block_cooldown_max: float = 900.0
    max_block_min: float = 30.0         # abort once total blocked time exceeds this
    max_handshakes: int = 20            # per session per run; more is treated as a block
    scrape_mode: str = COMPLETE

    def __post_init__(self):
        if isinstance(self.scrape_mode, str) and self.scrape_mode.startswith(CUSTOM_PREFIX):
            self.scrape_mode = selection_mode(self.scrape_mode.removeprefix(CUSTOM_PREFIX).split(","))
        elif not isinstance(self.scrape_mode, str) or self.scrape_mode not in SCRAPE_MODES:
            raise ValueError("scrape_mode must be one of: " + ", ".join(SCRAPE_MODES))

    def to_dict(self):
        return asdict(self)
