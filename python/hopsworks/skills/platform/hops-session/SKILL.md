---
name: hops-session
description: Use when moving a coding agent session between the user's machine and a Hopsworks terminal pod with hops session push, pull or start. Input a session; output the session landed on the pod or reclaimed locally. Covers the landing ack, session staging per working directory, and the git sync a push can do.
---

# Session teleport: landing, staging and git sync

`hops session` commands are in the hops skill, "Session (teleport)".

Notes:
1. Push and new wait briefly for the pod's landing ack, then print `Landed on pod`. On a cold start (the push that boots the pod) it may print `Not landed yet`; it still lands via the pod boot shell.
2. The watcher lands a pushed session only once a terminal is open (a tmux session exists). Open the terminal tab first, then run `hops session start`.
3. Sessions stage per working directory (a slug of the cwd). `claude --resume` resolves only from a path that hashes to the same slug, which `pull` prints for you.
4. `push` can sync your git checkout to the pod. It asks once how the pod should authenticate: an existing SSH key, a new passphrase-free key it generates for Hopsworks (`ssh-keygen`, then `gh ssh-key add` when the GitHub CLI is logged in; Linux/macOS/WSL only), or a provider personal access token registered with Hopsworks (the pod clones over HTTPS; the only option for an HTTPS remote). The answer is remembered in `~/.hops.toml`.
