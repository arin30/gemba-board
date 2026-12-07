# Nodes: run the agents on a second machine

Without a node, the agent sessions run on the computer of the board. A node is a second machine that the board
reaches through SSH. It can be a server, a virtual machine or a container. When a node exists, the agent
sessions run there.

The board makes its own SSH key. You do not give the board a private key.

## 1. Prepare the node

Do these steps on the node, as the user that runs the agents.

1. Install `git`, `tmux`, `bash` 4 or later, Python 3.11 or later and the GitHub program `gh`. Sign `gh` in.
2. Install the agent tools that you use, and sign each tool in.
3. Install the board package, and link the session script:

   ```sh
   pip install ./main-gemba
   sudo ln -s "$(python3 -c 'import gemba_main,os;print(os.path.dirname(gemba_main.__file__))')/agent_host/gemba-session" /usr/local/sbin/gemba-session
   ```

   Use a link and not a copy. The script reads other files from its own folder.
4. Register the report plugin for each tool: `gemba-session install-plugin claude`.

## 2. Let the board in

1. On the board, open Settings and find the part "Machines that run the agents".
2. Copy the line with the board's key from that part.
3. On the node, add the line to the file `~/.ssh/authorized_keys` of the user.

With this line, the board can run the session script and no other command on the node.

## 3. Add the node

1. In the same part of Settings, fill in the form "Add a node": a name, the user and address (`user@address`)
   and the SSH port.
2. Use the form "Test a node". The first test accepts the host key of the node and stores it.
3. When the test passes, the next agent session runs on the node.

To go back to the computer of the board, remove the node.

## Limits in this release

- The board uses one node for all agent sessions.
- A node has the role "agents". The role "vault" (a machine that keeps a signed receipt of each edit) is set
  with an environment variable and not in Settings.
