# docs/recipes/tracker-moved.md -- replace a tracker's address: preview,
# then the confirmed apply.
Output demo/output/cli-tracker.mp4

Source demo/cli-common.tape
Set Height 1140

Hide
Source demo/guard.tape
Show

Sleep 500ms
Type `qbit-ops trackers replace \`
Enter
Type `  --source tracker-mirror.example:6969 \`
Enter
Type `  --target \`
Enter
Type `  "http://tracker-new.example:6969/announce"`
Sleep 700ms
Enter
Wait+Screen /PREVIEW/
Sleep 2s
Screenshot demo/output/cli-tracker.png
Sleep 1500ms

Hide
Ctrl+L
Show

Type `qbit-ops trackers replace \`
Enter
Type `  --source tracker-mirror.example:6969 \`
Enter
Type `  --target \`
Enter
Type `  "http://tracker-new.example:6969/announce" \`
Enter
Type `  --no-dry-run`
Sleep 500ms
Enter
Wait+Screen /y\/n/
Sleep 1500ms
Type "y"
Sleep 300ms
Enter
Wait+Screen /APPLIED/
Sleep 3s
