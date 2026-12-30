"""Code check that a screen-test session is a test account (Argus S1, 29 Nov). Only a test account may send answers to the
external judge (Codex). No Playwright here, so a unit test can load it."""
TEST_DOMEIN = "test.invalid"


def is_testaccount(email) -> bool:
    """True only for an address under the reserved test domain (test.invalid). Anything else, empty or odd: False."""
    e = (email or "").strip().lower()
    return e.count("@") == 1 and e.rsplit("@", 1)[1] == TEST_DOMEIN and bool(e.split("@")[0])
