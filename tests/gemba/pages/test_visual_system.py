"""The visual system: one accent, one typeface, tabular numbers and the 4 px spacing scale (U-77, U-79, U-80, U-82)."""
import re
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[3] / "gemba/pages/templates"
TOKENS = (TEMPLATES / "tokens.css").read_text()
STYLE = (TEMPLATES / "console_style.html").read_text()


def test_colors_come_only_from_the_tokens_and_interactive_elements_use_the_one_accent():
    pages = {page.name: page.read_text() for page in TEMPLATES.glob("*.html")}
    assert [name for name, text in pages.items() if "<style" in text] == ["console_style.html"]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", STYLE)
    painted = {value for text in pages.values() for value in re.findall(r'\b(?:fill|stroke)="([^"]*)"', text)}
    assert painted <= {"none", "currentColor"}

    assert not re.search(r"--[a-z-]+:\s*#", TOKENS)  # every color token is light-dark(light, dark)
    assert re.findall(r"--(accent[a-z-]*):", TOKENS) == ["accent", "accent-hover", "accent-pressed", "accent-soft"]
    for selector in ("a {", "summary {", "button.primary {"):
        rule = next(line for line in STYLE.splitlines() if line.startswith(selector))
        assert "var(--accent)" in rule, selector


def test_text_uses_the_one_sans_serif_stack_and_code_the_mono_stack():
    assert re.findall(r"--(font-[a-z]+):", TOKENS) == ["font-sans", "font-mono"]
    declared = [value.strip() for value in re.findall(r"\bfont(?:-family)?:([^;}]+)", STYLE)]
    assert declared
    assert all(value in ("inherit", "var(--font-mono)") or value.endswith("var(--font-sans)") for value in declared), declared
    assert not [page.name for page in TEMPLATES.glob("*.html") if page.name != "console_style.html" and "font-family" in page.read_text()]


def test_no_text_is_set_smaller_than_the_smallest_text_token():
    # Every size is a text token; a size relative to its parent, such as code's 0.92em, is floored at --text-xs.
    sizes = re.findall(r"font-size:([^;}]+)", STYLE)
    assert sizes
    assert all(size.startswith("var(--text-") or size.startswith("max(var(--text-xs),") for size in sizes), sizes


def test_numbers_are_tabular_on_every_page():
    body = next(line for line in STYLE.splitlines() if line.startswith("body {"))
    assert "font-variant-numeric:tabular-nums" in body
    assert re.findall(r"font-variant-numeric:([^;}]+)", STYLE) == ["tabular-nums"]
    # A font shorthand resets the numerals to proportional, so only the body's sets a font; the rest inherit it.
    assert [value for value in re.findall(r"\bfont:([^;}]+)", STYLE) if value != "inherit"] == ["var(--text-md)/1.5 var(--font-sans)"]


def test_spacing_sits_on_the_4_px_scale():
    scale = [int(px) for px in re.findall(r"--space-\d+:\s*(\d+)px", TOKENS)]
    assert scale and all(px % 4 == 0 for px in scale)
    spacing = re.findall(r"\b(?:margin|padding|gap|inset)[a-z-]*:([^;}]+)", STYLE)
    off_scale = [value for value in spacing if any(int(px) % 4 for px in re.findall(r"(\d+)px", value))]
    assert off_scale == []
