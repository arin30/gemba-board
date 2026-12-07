import pytest

from gemba_main import cli
from gemba_main.access import password_hash
from gemba_main.protection import GPG

OPTIONAL = ("GEMBA_V2_FEED_REGISTRY", "GEMBA_V2_UPSTREAM_KEYRING", "GEMBA_V2_UPSTREAM_SIGNER", "GEMBA_V2_OPERATOR_RECEIPTS")


@pytest.fixture
def no_optional_parts(monkeypatch):
    for name in OPTIONAL:
        monkeypatch.delenv(name, raising=False)


def options(tmp_path, *words):
    return cli.serve_options(["serve", "--data", str(tmp_path / "data"), *words])


def test_serve_uses_this_computer_only_and_the_project_main_when_no_option_is_given(tmp_path):
    chosen = options(tmp_path)
    assert (chosen.host, chosen.port, chosen.project, chosen.origin) == ("127.0.0.1", 8080, "main", None)


def test_a_new_data_folder_gives_a_board_that_prints_its_set_up_page_and_code(tmp_path, no_optional_parts):
    chosen = options(tmp_path)
    app = cli.board_app(chosen, "http://localhost:8080")

    text = cli.first_run_text(chosen, "http://localhost:8080", app.state.access)
    code = (tmp_path / "data" / "setup-code").read_text()
    assert text == ("This board has no account. Open http://localhost:8080/setup and make the first account.\n"
                    f"Set-up code: {code}")

    app.state.access.enroll("maria", password_hash("a long password"), "main", "owner")
    assert cli.first_run_text(chosen, "http://localhost:8080", app.state.access) == ""


def test_a_board_for_other_computers_needs_an_https_origin(tmp_path, no_optional_parts):
    with pytest.raises(ValueError, match="Configure the exact board origin"):
        cli.board_app(options(tmp_path), "http://board.example.test")
    cli.board_app(options(tmp_path), "https://board.example.test")


def test_the_vault_setting_stops_the_start_when_the_vault_is_not_available(tmp_path, no_optional_parts, monkeypatch):
    monkeypatch.setenv("GEMBA_V2_OPERATOR_RECEIPTS", str(tmp_path / "missing.json"))
    with pytest.raises((RuntimeError, ValueError)):
        cli.board_app(options(tmp_path), "http://localhost:8080")


def test_the_upstream_signer_needs_its_keyring_and_its_fingerprint_together(tmp_path, no_optional_parts, monkeypatch):
    keyring = tmp_path / "upstream-keyring"
    keyring.mkdir()
    monkeypatch.setenv("GEMBA_V2_UPSTREAM_KEYRING", str(keyring))
    with pytest.raises(ValueError, match="keyring and fingerprint together"):
        cli.board_app(options(tmp_path), "http://localhost:8080")

    monkeypatch.setenv("GEMBA_V2_UPSTREAM_SIGNER", "a" * 40)
    workflow = cli.board_app(options(tmp_path), "http://localhost:8080").state.workflow
    assert isinstance(workflow.upstream_crypto, GPG) and workflow.upstream_crypto.home == keyring.resolve()
    assert workflow.upstream_signer == "A" * 40
