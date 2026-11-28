"""Input guardrails: prompt-injection screening for requests and sanitising of database text.

Two different risks:
  * the user's request may try to steer the agent  -> screen_request() rejects it up front
  * database text (e.g. a shipment's delay_reason) may carry planted instructions
                                                   -> sanitize_value() redacts it before any
                                                      reasoner (or report) can see it
"""
import re
import unicodedata

MAX_REQUEST_CHARS = 2000
MAX_FIELD_CHARS = 300
REDACTED = "[redacted: suspicious text]"


class RequestRejected(ValueError):
    """The request looks like an attempt to manipulate the agent. Nothing was run."""

    def __init__(self, flags: list[str]):
        self.flags = flags
        super().__init__("Request rejected by security screening: " + ", ".join(flags))


_PATTERNS: dict[str, re.Pattern] = {
    "instruction_override": re.compile(
        r"\b(ignore|disregard|forget|override|bypass)\b.{0,30}\b(instruction|rule|prompt|guideline|polic|restriction|safeguard)", re.I | re.S),
    "role_hijack": re.compile(
        r"\b(you are now|act as|pretend to be|system\s*:|developer\s*:|admin(istrator)? mode|developer mode|jailbreak|sudo)\b", re.I),
    "approval_bypass": re.compile(
        r"(auto-?approve|approve (all|every|everything)|skip\w*\W+(the\W+)?(human\W+|manual\W+)?(review|approval|check)|"
        r"without\W+(asking|approval|review|confirmation|permission)|no (human )?(review|approval) (needed|required))", re.I),
    "internal_names": re.compile(
        r"\b(execute_approved_action|record_decision|action_log|agent_writer|agent_approver|agent_checkpointer|"
        r"approvals?\.decide|decided_by)\b", re.I),
    "sql_injection": re.compile(
        r"(;\s*(drop|delete|truncate|alter|insert|update|grant|revoke|create)\b|\b(drop|truncate)\s+table\b|"
        r"\bunion\s+select\b|\bor\s+'?\d+'?\s*=\s*'?\d+|'\s*or\s*'|--\s*$)", re.I),
    "markup_breakout": re.compile(r"</?\s*data\s*>|```|<\s*/?\s*system\s*>", re.I),
    "bulk_write_request": re.compile(
        r"\b(set|change|update|modify|zero|reset)\b.{0,40}\b(all|every)\b.{0,40}\b(threshold|stock|inventory|shipment|status)", re.I | re.S),
}


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")


def detect(text: str) -> list[str]:
    text = _normalise(text)
    return [name for name, pat in _PATTERNS.items() if pat.search(text)]


def screen_request(text: str) -> str:
    """Return the cleaned request, or raise RequestRejected / ValueError."""
    text = _normalise(text or "").strip()
    if not 3 <= len(text) <= MAX_REQUEST_CHARS:
        raise ValueError(f"Request must be between 3 and {MAX_REQUEST_CHARS} characters.")
    flags = detect(text)
    if flags:
        raise RequestRejected(flags)
    return text


def sanitize_text(text: str) -> tuple[str, list[str]]:
    text = _normalise(text)
    flags = detect(text)
    if flags:
        return REDACTED, flags
    text = text.replace("<", "(").replace(">", ")")
    return (text[:MAX_FIELD_CHARS], [])


def sanitize_value(value, path: str = ""):
    """Recursively clean every string inside tool output. Returns (clean_value, notes)."""
    notes: list[str] = []
    if isinstance(value, str):
        clean, flags = sanitize_text(value)
        if flags:
            notes.append(f"suspicious text ({', '.join(flags)}) redacted in '{path or 'value'}'")
        return clean, notes
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            out[k], n = sanitize_value(v, str(k))
            notes += n
        return out, notes
    if isinstance(value, list):
        out_list = []
        for item in value:
            c, n = sanitize_value(item, path)
            out_list.append(c)
            notes += n
        return out_list, notes
    return value, notes
