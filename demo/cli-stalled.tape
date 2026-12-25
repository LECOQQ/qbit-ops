# docs/recipes/stalled-torrents.md -- ask why a stalled torrent is stuck.
# The listing before it is left out: its table needs a wider terminal.
Output demo/output/cli-stalled.mp4

Source demo/cli-common.tape
Set Height 430

Hide
Source demo/guard.tape
Show

Sleep 500ms
Type "qbit-ops explain torrent --hash 4275d26c"
Sleep 700ms
Enter
Wait+Screen /Next/
Sleep 2s
Screenshot demo/output/cli-stalled.png
Sleep 5s
