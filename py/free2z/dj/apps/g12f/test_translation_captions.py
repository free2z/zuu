"""Translation invariants read image captions as the renderer displays them.

A captioned image stores its caption as a JSON string literal
(``::caption["..."]``) and ``processMarkdown`` displays the decoded string.
The safety checks must judge that displayed text, not only the escaped
spelling, or an escape can separate characters that sit together on the page.
``scripts/free2z/check-translation-url-oracle.py`` renders the same shapes
through the real renderer; these are the pure-function regressions.

Pure functions of strings: no database, provider or charge.
"""
import json
from pathlib import Path

import pytest

from dj.apps.g12f.translation import safety, settlement

ADDRESS = json.loads(
    Path(__file__).with_name("test_translation_zcash_bypasses.json").read_text()
)["address"]
IMAGE = "![park](https://free2z.cash/a.png)"


def page(prose, caption_literal):
    return f"{prose}\n\n{IMAGE}\n::caption[{caption_literal}]\n"


def codes(source, translated):
    return {v.code for v in safety.find_violations(source, translated)}


# --------------------------------------------------------------------------- #
# The decoder mirrors parseCaptionedImage (image-caption.ts)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("literal", "expected"),
    [
        ('"Snow in the park"', "Snow in the park"),
        ('"Line one\\nLine two"', "Line one\nLine two"),
        ('"a\\tb\\rc"', "a\tb\rc"),
        ('"say \\"hi\\" \\\\ bye"', 'say "hi" \\ bye'),
        ('"\\ud800x"', "\ud800x"),  # JSON.stringify escapes a lone surrogate
        ('"é 😀"', "é 😀"),
        # Not JSON.stringify's spelling: the renderer shows the line verbatim.
        ('"\\u0024999"', None),
        ('"\\u00e9"', None),
        ('"\\/"', None),
        ('"\\uD800x"', None),
        ('"\\ud83d\\ude00"', None),
        # Empty, invalid, or a forbidden control character.
        ('""', None),
        ('"\\x41"', None),
        ('"a\\u0001b"', None),
        ('"a\\bb"', None),
        ('"a\\fb"', None),
        ('"raw\ttab"', None),
    ],
)
def test_caption_decoder_matches_the_renderer(literal, expected):
    assert safety.decode_caption_literal(literal) == expected


def test_display_view_substitutes_decoded_text_and_keeps_line_structure():
    text = page("Hello", '"one\\ntwo\\tthree"') + "after\n"
    view = safety.caption_display_view(text)
    assert view == f'Hello\n\n{IMAGE}\n::caption["one two\tthree"]\nafter\n'
    assert view.count("\n") == text.count("\n")


@pytest.mark.parametrize("literal", ['"\\u0024999"', '"Snow in the park"'])
def test_display_view_leaves_rejected_or_escape_free_literals_alone(literal):
    text = page("Hello", literal)
    assert safety.caption_display_view(text) == text


# --------------------------------------------------------------------------- #
# Escapes cannot hide a changed amount
# --------------------------------------------------------------------------- #
SOURCE = page("A photo.", '"Snow in the park"')


@pytest.mark.parametrize("escape", ["\\t", "\\n", "\\r", "\\r\\n"])
def test_escaped_whitespace_cannot_hide_an_introduced_amount(escape):
    translated = page("Una foto.", f'"Nieve ${escape}999"')
    assert "amount_not_in_source" in codes(SOURCE, translated)


@pytest.mark.parametrize("escape", ["\\t", "\\n", "\\r"])
def test_escaped_whitespace_cannot_hide_a_changed_zip321_amount(escape):
    source = f"Donate: zcash:{ADDRESS}?amount=1\n\n{IMAGE}\n::caption[\"Snow\"]\n"
    translated = (
        f"Donar: zcash:{ADDRESS}?amount=1\n\n{IMAGE}\n"
        f'::caption["zcash:{ADDRESS}?amount=500{escape}gracias"]\n'
    )
    assert "zip321_amount_not_in_source" in codes(source, translated)
    # The payment-amount invariant fails the job; it is not a warning.
    assert not settlement.delivers_with_warning("zip321_amount_not_in_source")


def test_caption_in_a_block_quote_is_decoded_too():
    source = f"> {IMAGE}\n> ::caption[\"Snow\"]\n"
    translated = f"> {IMAGE}\n> ::caption[\"Nieve $\\t999\"]\n"
    assert "amount_not_in_source" in codes(source, translated)


# --------------------------------------------------------------------------- #
# Faithful translations stay clean
# --------------------------------------------------------------------------- #
def test_faithful_caption_translation_with_escapes_has_no_violations():
    source = page("Support us.", '"Price:\\t$5\\nThank you, \\"friend\\""')
    translated = page("Apóyanos.", '"Precio:\\t$5\\nGracias, \\"amigo\\""')
    assert safety.find_violations(source, translated) == []


def test_a_displayed_source_caption_authorizes_the_same_amount():
    source = page("Support us.", '"Price:\\t$5"')
    translated = page("Apóyanos. $5", '"Precio:\\t$5"')
    assert "amount_not_in_source" not in codes(source, translated)


def test_unchanged_caption_payment_uri_is_not_flagged():
    literal = f'"zcash:{ADDRESS}?amount=2 \\nthanks \\t$5"'
    source = page("Donate.", literal)
    translated = page("Donar.", literal)
    assert safety.find_violations(source, translated) == []


def test_both_views_are_reported_together():
    translated = page("Una foto. $7", '"Nieve $\\t999"')
    violations = safety.find_violations(SOURCE, translated)
    amounts = [v for v in violations if v.code == "amount_not_in_source"]
    assert len(amounts) == 1
    assert set(amounts[0].items) == {"$7", "$\t999"}
