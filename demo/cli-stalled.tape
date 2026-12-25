# docs/recipes/stalled-torrents.md -- list the stalled, unfinished
# torrents, then ask why one of them is stuck.
Output demo/output/cli-stalled.mp4

Source demo/cli-common.tape
# The torrent table carries full hashes: below 112 columns the names are
# squeezed to one word a line, so this one has a smaller font.
Set FontSize 18
Set Width 1280

Sleep 500ms
Type "qbit-ops torrents list --stalled --incomplete"
Sleep 600ms
Enter
Wait+Screen /matched/
Sleep 4500ms

Hide
Ctrl+L
Show

Type "qbit-ops explain torrent --hash ee1ef0c7ce4"
Sleep 700ms
Enter
Wait+Screen /Next/
Sleep 2s
Screenshot demo/output/cli-stalled.png
Sleep 4s
