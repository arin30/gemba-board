# The stand-in harness of the rehearsal (docs/rehearsal.md). Its tool is the program "demo" in this folder.
# The rehearsal image copies this file into the folder harnesses of the installed board.
# gemba/agents/agent_host/harnesses/README.md tells what each function must do and print.

harness_title() { echo "Demo agent"; }

harness_default() { echo "demo"; }

harness_needs_effort() { false; }

# The program reads no typed text, so the script starts it again for each message.
harness_takes_text() { false; }

harness_start() {
  tmux new-session -d -s "$name" -c "$wt" -e "PATH=$PATH" demo "$here/gemba_plugin.py" "$name"
}

harness_activity() { echo "$2"; }

harness_signed_in() { echo true; }

harness_models() { echo '{"models": [["demo", ""]]}'; }

harness_usage() { echo null; }

harness_tokens() { echo null; }

harness_update() { echo "not supported" >&2; return 6; }

# The program calls the plugin by its path, so it has no registration.
harness_plugin_installed() { echo true; }

harness_install_plugin() { echo "not supported" >&2; return 6; }
