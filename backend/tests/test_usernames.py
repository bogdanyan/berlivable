"""Unit tests for the username generator.

Pure function, no DB — asserts determinism (the property that makes it race-proof) and the
name-derived base shape.
"""

from app.core.usernames import generate_username


def test_generation_is_deterministic_for_an_email() -> None:
    # Same inputs -> same handle: this is what lets us skip a "is it taken?" DB lookup.
    a = generate_username("john.doe@example.com", "John", "Doe")
    b = generate_username("john.doe@example.com", "John", "Doe")
    assert a == b


def test_base_derives_from_name_and_surname_initial() -> None:
    handle = generate_username("john.doe@example.com", "John", "Doe")
    assert handle.startswith("JohnD")
    # A numeric suffix follows the base.
    assert handle[len("JohnD") :].isdigit()


def test_falls_back_to_email_local_part_without_a_name() -> None:
    handle = generate_username("alice@example.com")
    assert handle.startswith("alice")


def test_salt_changes_the_handle() -> None:
    base = generate_username("x@example.com", "John", "Doe", salt=0)
    salted = generate_username("x@example.com", "John", "Doe", salt=1)
    assert base != salted


def test_different_emails_generally_differ() -> None:
    assert generate_username("a@example.com", "John", "Doe") != generate_username(
        "b@example.com", "John", "Doe"
    )


def test_email_casing_does_not_affect_the_suffix() -> None:
    # The suffix hashes the *normalized* (lower-cased) email, so the disambiguator is casing-
    # independent (the human base still reflects the raw local-part). In practice the email
    # reaching this helper is already normalized upstream.
    suffix = generate_username("alice@example.com", "Jo", "Do")[len("JoD") :]
    upper_suffix = generate_username("ALICE@Example.COM", "Jo", "Do")[len("JoD") :]
    assert suffix == upper_suffix
