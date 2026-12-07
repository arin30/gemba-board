# Accounts and roles

Each account has one role in each project that it can open. The owner manages accounts and roles in Settings,
in the part "People and access". Each form there asks for the owner's password.

## The roles

| Role | Use |
| --- | --- |
| owner | Leads the project. Can do each action. A project always has one owner or more. |
| maintainer | Works on the items: adds, plans and triages them, and changes the tuning settings. |
| member | Reads the board and completes the actions that have the member's name. |
| viewer | Reads the board. |

A grant of a role other than owner has an end date.

## The actions

A role is a list of actions. The table "What each role can do" in Settings shows the lists that are active.

| Action | What it allows |
| --- | --- |
| `read` | Open the pages of the project. |
| `history` | Read the history of settings and access. |
| `write` | Add a work item and edit its text. |
| `triage` | Accept, plan, move and close work items. |
| `own_action` | Complete the actions in My actions that have the person's name, and set personal choices. |
| `tune` | Change the notice settings and the sizes that the agents request. |
| `operate` | Change the other settings, see the agents and the alerts, talk to the factory, and manage accounts. |

## What the owner can do in Settings

- **Invite an account or change a role.** A password makes a new account. Give the password to the person
  through a safe channel.
- **Revoke access.** The account can no longer open the project.
- **Set a new password for an account.** The board signs the account out on each device.
- **Change what a role can do.** Type the full list of actions for the role. The change applies to each project
  of the board. The board refuses a change that removes `operate` from the owner role.

Each person can add a passkey to their own account on the page of their personal settings.
