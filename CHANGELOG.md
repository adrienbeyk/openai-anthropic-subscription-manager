# Changelog

## 2.1.3

A reliability release: switching now answers at once, recovers by itself, and says what is happening.

- New: **Reopen Codex** on the account in use, for a Codex that is blank, stuck or does not open. The account and all chats stay.
- Fixed: Codex opened blank with "Something went wrong when opening your profile" after an earlier copy could not finish closing. The files that the dead copy still locks are now replaced by identical unlocked copies before Codex opens. The set-aside folders are removed after three days.
- Fixed: the panel said "Codex now uses…" even when its window had not opened. It now checks that Codex really has its window data, and says so if not.
- Fixed: one helper frozen by macOS blocked every later switch until the Mac was restarted. A frozen helper is now recognised and ended, and its lock is replaced. Helpers that are working, waiting for a sign-in or making a backup are never touched.
- Fixed: tidying old copies could freeze in the middle of a switch. Moving a folder now has a time limit, and nothing is removed when moves do not work.
- Switching is quicker: it goes on as soon as Codex has closed or opened, instead of waiting a fixed time.
- The panel shows each step and the seconds while something runs, and the menu bar icon changes until it is done.
- New: an early warning. Every ten minutes the app moves one tiny folder of its own. If macOS does not finish that, the panel says that the Mac needs a restart. In that state Codex can hang when you send a message, open blank or not open at all.
- **Show Activity Log** in the menu: what ran, how long it took and how it ended. The log stays on your Mac and holds no tokens and no chats.
- Fixed: **Switch did nothing** and the spinner never stopped. One account check frozen by macOS left the panel waiting forever, so later clicks were silently put on hold. Every check now has a time limit, each provider is read on its own, and a click always answers at once.
- Fixed: a limit check that could not close its helper kept the account locked for hours. It now gives up after a few seconds, and a switch ends a running check early instead of waiting for it.
- Fixed: Codex did not reopen after a switch when an earlier copy had frozen while quitting. The switcher now checks that Codex came up and starts a new copy if it did not. If Codex itself is frozen and cannot be closed, it says so and changes nothing.
- A login renewed by a check that was cut off is saved back before its temporary copy is removed, so that account keeps working.
- "Sign in again" appears only when the provider refuses the login, not when a check fails because the Mac is offline or the provider is slow.
- When something has been stuck for more than ten minutes, the panel says since when and what clears it.
- After a Codex switch the panel says which account is in use, instead of technical text.
- Installing an update copies the new app in first, then swaps it.

## 2.1.1

- The app is now called **AI Subscription Manager** (the README, pictures, Homebrew cask and release titles too). Saved logins, settings and side-by-side windows are kept: it is the same app with the same identity.
- `make install` and Homebrew replace the older **Subscription Manager** (or **OpenAI Account Switch**) app. If you installed 2.1.0 from the disk image, drag the old **Subscription Manager** from Applications to the Trash after installing this one.
- Command-line links made by `make install-cli` point into the app, so run it again after upgrading.

## 2.1.0

- Renamed **Subscription Manager** (the repository is now `openai-anthropic-subscription-manager`). Installing it replaces the older "OpenAI Account Switch" app; saved logins and settings are kept.
- A logo and app icon: two overlapping squares, two subscriptions, sharing one conversation.
- One universal app for Apple silicon and Intel Macs, built for macOS 13 or later. Earlier builds needed the macOS version they were built on.
- A disk image that always has the same name, so the README's Download button gets the latest release.
- New panel in place of the menu: an OpenAI section and an Anthropic section, one row per account with its email, plan, a bar of what is left of each limit, the reset time and the reading's age. Click a row to select it; Switch, Refresh and Remove appear there. **+** and **↻** in each section header.
- Live limits from each provider's own tool: `codex app-server` for Codex (the login in use is read without its refresh token, so the running app's login is never renewed or disturbed) and Claude Code's usage report for Claude (**Sign In…** once per account), with Claude Desktop's own usage record as a fallback. Old readings are drawn in gray; windows whose reset time has passed show as renewed.
- Open Side by Side: any saved account you are not using opens in one more Codex or Claude window, already signed in with its saved login. While it is open it can't be switched to or removed; its renewed login is saved back when it closes.
- Side windows bring your chats. Codex windows share Codex's thread database, settings, instructions and skills. Claude windows open with every Code chat (each continues from its latest turn) and Claude's preferences, and exchange newly started chats with the main window. Permission settings (bypass permissions, auto mode, permission modes, trusted folders) are never copied; each window keeps its own. The panel warns when one Claude chat is open in two windows.
- Claude reset times: a clear "Reset times need a one-time sign-in" line with **Sign In…** replaces "Connect Limits", and a newly added Claude account is offered it right away.
- Remove an account (its saved login goes to the Trash; the account in use is refused).
- Add Codex Account works with current Codex builds, whose command-line tool moved inside the app. New accounts are named after their email.
- Claude: a new login copy is saved only when the login itself changes, not when unrelated cookies rotate. Older copies move to the Trash (the newest three per account are kept). Project order and sidebar sections follow a switch, and Undo restores them.
- A second Claude or Codex copy started with its own `--user-data-dir` is never quit, counted as running, or switched. Its agents are found by their own CODEX_HOME or their parent window, so a Codex switch no longer stops them or refuses to run.
- The Codex engine takes the same lock as the app, so a limit check never renews a login while a terminal switch installs it.
- Claude: tidying old copies can no longer undo a finished switch; the sidebar layout is journaled before it changes; usage checks never count as Claude running and never race a sign-in.
- Leftover temporary folders from an interrupted check or sign-in are removed after an hour.
- Undo refuses to restore a Claude login that a side window renewed after the switch (Switch uses the newest one), and a terminal switch refuses a Codex account that is open side by side or has a newer login from it.
- The engine creates its lock file when it is missing, so a command-line-only install can switch.
- Faster, steadier refresh: once a minute and when the panel opens, instead of every 10 seconds.
- Release disk image, Homebrew cask (this repository is the tap), CI and release workflows.
- Requires macOS 13.

## 2.0.8

- Claude Desktop support: switching with a journaled, undoable transaction, automatic capture of signed-in accounts, local Code chats carried across accounts, compatibility checks against the installed app, optional verified backups.
- One menu for both providers and a unified `account-switcher` JSON command line.

## 1.0.0

- One-click switching between ChatGPT accounts for the Codex desktop app, keeping one conversation store and the account-scoped project view.
