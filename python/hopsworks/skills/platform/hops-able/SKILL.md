---
name: hops-able
description: Use when listing, forking, sharing or setting the spend budget of Hopsable systems from the hops CLI, or signing the CLI in to Hopsable. Input a Hopsable system id; output the user's systems, a new forked system, who reads a system, or a system's spend and budget.
---

# hops able: Hopsable systems

`hops able` works on Hopsable's own objects. Every command takes `--json`.

## Address

The CLI reads the Hopsworks variable `hopsable_url`. When the variable is unset (404), the CLI uses the env `HOPSABLE_URL`. Any other failed read of the variable also falls back to `HOPSABLE_URL` when it is set. The address must be https, except plain http to `127.0.0.1`, `localhost`, `::1` or `host.docker.internal`. It may not carry a user, a path, a query or a fragment.

## Credentials

- In a Hopsable sandbox (`HOPSABLE_SANDBOX=1`), the CLI sends its Hopsworks API key. No login is needed, and `login` and `logout` refuse to run.
- On a laptop, `hops able login` opens the browser at Hopsable. After "Allow the hops CLI", the browser hands a code to the CLI on 127.0.0.1. The browser must run on the same computer as the CLI. The token is kept in `~/.hops-able.json` (mode 600) and is sent only to the Hopsable that issued it.

## Commands

```bash
hops able login                       # sign in through the browser on this computer
hops able system list                 # ID, NAME, PROJECT, STATUS, UPDATED
hops able system fork <system id>     # prints: Forked <id> into <new id>.
hops able system budget <system id>   # prints: Spent $3.42 of $10. (or "of no budget")
hops able system budget <system id> --usd 10   # sets the budget, whole USD from 1 to 1,000,000
hops able system budget <system id> --clear    # removes it
hops able system share <system id>    # READER, ROLE, SINCE of each reader
hops able system share <system id> <email>     # lets that member of the project read it
hops able system unshare <system id> <email>   # stops that member reading it
hops able logout                      # revokes and removes this computer's token
```

A system's budget caps its lifetime model and sandbox spend. At the cap the system stops until the budget is raised; the account's credit and other systems are unchanged. Gateway calls the system's own code makes, and the tokens of turns on the user's own model key, are not counted. `budget` runs on a laptop login only: in a sandbox Hopsable answers 403, for any system.

A share lets a member of the system's project, who has a Hopsable account, read it: the chat with its tool calls, the files and the assets. A reader cannot send messages, run anything or open the preview. A file that may hold a secret is listed as hidden, and a secret the owner saved in Hopsworks shows as `[token hidden]`. The share holds only while the reader is a member of the project. Hopsable scrubs the system's stored history before the first read, and refuses the share while the agent works (409). The READER column shows the reader's email in Hopsable, else their Hopsworks username; `unshare` takes that value or the email the share was made with. Sharing with a reader again changes nothing. `unshare` of someone who does not read the system exits 1 with "<email> does not read this system." `--role edit` answers "Edit sharing is not available yet." `share` and `unshare` run on a laptop login only: in a sandbox Hopsable answers 403.

A fork works on an idle system. Each `fork` invocation sends one new fork id. The new system is named after its source with " (fork)" and shows in `system list` at once.

## Errors

| Message | Meaning |
|---|---|
| This Hopsworks has no Hopsable. | The variable is unset and `HOPSABLE_URL` is not set. |
| Cannot read hopsable_url from <host>. | The variable read failed and `HOPSABLE_URL` is not set. |
| The Hopsable address <value> is not valid. | The address breaks the rules above. |
| Cannot reach Hopsable at <origin> from here. | No connection. In a sandbox, web access may be off or held. |
| Run hops able login. | No token for this Hopsable, or Hopsable refused it. |
| A sandbox needs no login. | `login` or `logout` ran with `HOPSABLE_SANDBOX=1`. |
| This login was not started here. | The browser's callback did not match this login. The CLI keeps waiting. |
| No login arrived in 5 minutes. | Nobody allowed the login in time. Run it again. |
| Hopsable answered with a redirect | hops follows no redirect. Check the address. |

Hopsable's own refusals print as it words them: a busy system (409), a limit reached (429), Hopsable restarting (503), not allowed (403), or not found (404).
