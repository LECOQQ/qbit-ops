// An old link to a section that moved still arrives: the reference pages
// were split. Both sides are relative to the root of the site, and
// scripts/check_site_files.py reads this table from the built site.
(() => {
  const moved = {
    "COMMANDS/#-adding-magnets-urls-and-files": "reference/adding-and-importing/#-add-magnets-urls-and-files",
    "COMMANDS/#-bulk-category-and-tag-management": "reference/categories-tags-limits/#-categories-and-tags",
    "COMMANDS/#-bulk-rate-limiting": "reference/categories-tags-limits/#-speed-limits",
    "COMMANDS/#-common-recipes": "#what-do-you-need-to-do",
    "COMMANDS/#-comparing-two-exports": "reference/backup-and-restore/#-compare-two-exports",
    "COMMANDS/#-deleting-torrents": "reference/deleting-and-space/",
    "COMMANDS/#-finding-a-torrent-by-name": "reference/lists-and-search/#-finding-a-torrent-by-name",
    "COMMANDS/#-importing-torrent-files": "reference/adding-and-importing/#-import-torrent-files",
    "COMMANDS/#-library-statistics": "reference/status-and-reports/#-library-statistics",
    "COMMANDS/#-mutation-rules": "COMMANDS/#-preview-then-apply",
    "COMMANDS/#-peers": "reference/status-and-reports/#-peers",
    "COMMANDS/#-rotating-a-passkey": "reference/trackers-and-passkeys/#-rotate-a-passkey",
    "COMMANDS/#-status-and-the-tui": "reference/status-and-reports/#-status",
    "COMMANDS/#-undoing-a-change": "reference/undo/",
    "COMMANDS/#-versions": "reference/status-and-reports/#-versions",
    "COMMANDS/#-what-each-tracker-weighs": "reference/trackers-and-passkeys/#-what-each-tracker-carries",
    "COMMANDS/#-what-trackers-status-reports": "reference/trackers-and-passkeys/#-which-tracker-is-in-trouble",
    "COMMANDS/#-what-was-sent-and-received": "reference/status-and-reports/#-what-was-sent-and-received",
    "COMMANDS/#a-hash-prefix-needs-8-characters-here": "reference/lists-and-search/#-finding-a-torrent-by-name",
    "COMMANDS/#combining": "FILTERS/",
    "COMMANDS/#cost": "FILTERS/#tracker",
    "COMMANDS/#filters": "FILTERS/#-every-filter",
    "COMMANDS/#filters-narrow-the-corpus-they-never-widen-it": "reference/lists-and-search/#-finding-a-torrent-by-name",
    "COMMANDS/#machine-output": "reference/lists-and-search/#-finding-a-torrent-by-name",
    "COMMANDS/#modes": "reference/lists-and-search/#-finding-a-torrent-by-name",
    "COMMANDS/#naming-the-tracker-a-mutation-acts-on": "reference/trackers-and-passkeys/#-add-remove-or-replace-a-tracker",
    "COMMANDS/#reading-the-numbers": "reference/trackers-and-passkeys/#-what-each-tracker-carries",
    "COMMANDS/#reading-the-numbers_1": "reference/status-and-reports/#-library-statistics",
    "COMMANDS/#several-at-once": "reference/several-instances/#-several-at-once",
    "COMMANDS/#sorting": "reference/trackers-and-passkeys/#-what-each-tracker-carries",
    "COMMANDS/#sorting-torrents-list": "reference/lists-and-search/#-sorting-and-limiting-the-list",
    "COMMANDS/#status-line-for-bars-and-prompts": "reference/status-and-reports/#-a-line-for-your-status-bar",
    "COMMANDS/#the-columns-do-not-add-up-on-purpose": "reference/trackers-and-passkeys/#-what-each-tracker-carries",
    "COMMANDS/#three-different-clocks": "FILTERS/#time",
    "COMMANDS/#two-blocks-that-must-not-be-confused": "reference/status-and-reports/#-library-statistics",
    "COMMANDS/#two-selectors-that-stand-apart": "reference/lists-and-search/#-one-torrent-or-everything",
    "COMMANDS/#units-without-ambiguity": "FILTERS/#-units",
    "COMMANDS/#what-counts-as-a-tracker": "FILTERS/#tracker",
    "COMMANDS/#what-tolerant-does-not-mean": "reference/lists-and-search/#-finding-a-torrent-by-name",
    "COMMANDS/#when-a-category-change-moves-files": "reference/categories-tags-limits/#-a-category-change-can-move-files",
    "COMMANDS/#where-the-filters-work": "FILTERS/#-commands-that-take-the-filters",
    "INSTALL/#-from-pypi": "INSTALL/#-uv",
    "INSTALL/#-one-file-per-instance": "reference/connect/#-a-file-belongs-to-its-host",
    "INSTALL/#-then-turn-on-completion": "INSTALL/#-completion",
    "INSTALL/#-upgrading": "INSTALL/#-upgrade",
    "INSTALL/#-with-docker": "INSTALL/#-docker",
    "INSTALL/#-with-homebrew": "INSTALL/#-homebrew",
    "INSTALL/#-with-the-install-script": "INSTALL/#-script",
    "MCP/#-install-and-run": "MCP/",
    "MCP/#-what-it-is-not": "MCP/#-tools"
  };
  // This file is one folder below the root, whatever prefix serves the site.
  const root = new URL("..", document.currentScript.src);
  const arrive = () => {
    const page = location.pathname.slice(root.pathname.length);
    const key = page.replace(/index\.html$/, "") + location.hash;
    if (Object.hasOwn(moved, key)) {
      location.replace(new URL(moved[key], root));
    }
  };
  addEventListener("hashchange", arrive);
  arrive();
})();
