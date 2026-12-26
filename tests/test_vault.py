import pytest

from discovery_team.logins import TrialLogins
from discovery_team.store import Project
from discovery_team.vault import Leak, MemoryBackend, Vault, make_persona, new_password


@pytest.fixture()
def vault():
    v = Vault(MemoryBackend())
    v.set("name", "Robin Marlowe")
    v.set("email", "robin.marlowe@owner-co.example")
    v.set("phone", "+44 7700 900123")
    v.set("company", "Owner Co Ltd")
    return v


def test_only_approved_details_are_filled_in(vault):
    assert vault.fill("{{owner.email}}", {"email"}) == "robin.marlowe@owner-co.example"
    with pytest.raises(Leak):
        vault.fill("{{owner.phone}}", {"email"})
    with pytest.raises(Leak):
        vault.fill("{{owner.job_title}}", {"job_title"})  # approved but never set up


def test_persona_and_trial_placeholders(vault):
    persona = make_persona("research.inbox@mail.example", seed=1)
    assert vault.fill("{{persona.name}} / {{persona.email}} / {{trial.password}}", set(), persona, "pw!1") \
        == f"{persona['name']} / research.inbox@mail.example / pw!1"
    with pytest.raises(Leak):
        vault.fill("{{persona.phone}}", set(), persona)  # a phone number is never invented
    with pytest.raises(Leak):
        vault.fill("{{trial.password}}", set(), persona, None)


@pytest.mark.parametrize("text", [
    "Hello, I am Robin Marlowe", "contact robin.marlowe@owner-co.example", "my number is +44 7700 900123",
    "call 07700 900123 or 447700900123", "from Owner Co Ltd", "Dear Marlowe,", "ROBIN",
])
def test_unapproved_owner_details_are_caught_in_anything_typed_or_sent(vault, text):
    with pytest.raises(Leak):
        vault.scan(text, set())


def test_phone_numbers_are_matched_by_their_digits(vault):
    with pytest.raises(Leak):
        vault.scan("Reach me on 44-7700-900-123", set())
    with pytest.raises(Leak):
        vault.scan("+447700900123", set())


def test_approved_details_pass_and_ordinary_text_passes(vault):
    vault.scan("robin.marlowe@owner-co.example", {"email"})
    vault.scan("The Starter plan costs 12 dollars a month for a studio in Leeds.", set())


def test_saved_pages_hide_every_owner_detail(vault):
    page = "Welcome Robin Marlowe (robin.marlowe@owner-co.example) of Owner Co Ltd, phone +44 7700 900123."
    out = vault.redact(page)
    assert "Robin" not in out and "Marlowe" not in out and "owner-co.example" not in out and "Owner Co Ltd" not in out \
        and "7700" not in out
    assert "{{owner.email}}" in out


def test_the_inbox_check_catches_a_display_name_that_shows_the_owner(vault):
    assert vault.shows_owner("Robin Marlowe <research.inbox@mail.example>")
    assert not vault.shows_owner("Research Desk <research.inbox@mail.example>")


def test_forgetting_removes_everything_and_unknown_keys_are_refused(vault):
    with pytest.raises(ValueError):
        vault.set("passport", "X1")
    vault.forget()
    assert vault.keys_present() == []


def test_a_persona_is_invented_has_no_phone_and_uses_the_given_inbox():
    p = make_persona("inbox@mail.example", seed=3)
    assert set(p) == {"name", "first_name", "last_name", "email"} and p["email"] == "inbox@mail.example"
    assert len({make_persona("a@b.c")["name"] for _ in range(30)}) > 3


def test_generated_passwords_are_strong_and_not_repeated():
    pws = {new_password() for _ in range(50)}
    assert len(pws) == 50 and all(len(p) == 20 for p in pws)


def test_trial_logins_are_one_file_per_vendor_and_logged_for_deletion(tmp_path):
    p = Project(tmp_path)
    logins = TrialLogins(p)
    a1, a2, b = logins.password("Acme Co"), logins.password("Acme Co"), logins.password("Beta Ltd")
    assert a1 == a2 and a1 != b and logins.exists("Acme Co")
    assert (tmp_path / "logins" / "acme-co.json").exists() and (tmp_path / "logins" / "beta-ltd.json").exists()
    events = [e for e in p.read_jsonl("changes.jsonl") if e["what"] == "login_saved"]
    assert {e["vendor"] for e in events} == {"acme-co", "beta-ltd"}
    assert a1 not in (tmp_path / "log.txt").read_text(encoding="utf-8") if (tmp_path / "log.txt").exists() else True
