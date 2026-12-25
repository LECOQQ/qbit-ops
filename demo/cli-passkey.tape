# docs/recipes/change-passkey.md -- both keys at hidden prompts, the
# preview, then the confirmed apply.
Output demo/output/cli-passkey.mp4
Output demo/output/cli-passkey.gif

Source demo/cli-common.tape
Set Height 1170

Hide
Source demo/guard.tape
Show

Sleep 500ms
Type "qbit-ops trackers replace-passkey"
Sleep 500ms
Enter
Wait+Screen /Old passkey/
Sleep 700ms
Type "demo-old-passkey"
Sleep 300ms
Enter
Wait+Screen /New passkey/
Sleep 500ms
Type "demo-new-passkey"
Sleep 300ms
Enter
Wait+Screen /PREVIEW/
Sleep 2s
Screenshot demo/output/cli-passkey.png
Sleep 2s

Hide
Ctrl+L
Show

Type "qbit-ops trackers replace-passkey --no-dry-run"
Sleep 500ms
Enter
Wait+Screen /Old passkey/
# A hidden prompt drops what arrives before it has taken the terminal.
Sleep 700ms
Type "demo-old-passkey"
Sleep 300ms
Enter
Wait+Screen /New passkey/
Sleep 500ms
Type "demo-new-passkey"
Sleep 300ms
Enter
Wait+Screen /y\/n/
Sleep 2s
Type "y"
Sleep 300ms
Enter
Wait+Screen /APPLIED|[Ss]ubmitted|replaced/
Sleep 4s
