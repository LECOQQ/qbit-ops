# Changelog

All notable changes will be documented here, using the [Keep A Changelog](https://keepachangelog.com/en/1.0.0/) formalism,
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html)

## [0.9.0](https://github.com/LECOQQ/qbit-ops/compare/v0.8.0...v0.9.0) (2026-12-27)


### ⚠ BREAKING CHANGES

* a configuration error now exits 4, not 1. doctor keeps 2; version and the bar formats of status keep 0.
* with QBIT_HOST exported, a file holding an empty or unreadable QBIT_HOST line is no longer used.
* add --delete-shared-files to delete shared files too
* replace-passkey --passkey-stdin refuses extra lines
* **config:** when the shell exports a QBIT_HOST for another instance than a settings file names, the proxy, certificate and other variables of that file are no longer applied. Export them in the shell, or use a file written for that instance through QBIT_OPS_ENV_FILE.
* a setup that exported QBIT_HOST alone and took the login of another instance's file must now export the user and password, or the API key, with the host.
* `ExplanationFinding.next_commands` is left empty by qbit_core, so a library caller reads `next_steps` instead.
* trackers replace-passkey --new-passkey-stdin is now --passkey-stdin

### Features

* answer -h and show examples on every command ([#294](https://github.com/LECOQQ/qbit-ops/issues/294)) ([8fb2e46](https://github.com/LECOQQ/qbit-ops/commit/8fb2e461996ddee3e31c35286a739f29c8163aee))
* **cli:** add magnets, URLs and files with torrents add ([#107](https://github.com/LECOQQ/qbit-ops/issues/107)) ([a8e2238](https://github.com/LECOQQ/qbit-ops/commit/a8e2238bae8416548ce15c169ee35866360754d2))
* **cli:** explain a torrent its tracker no longer registers ([#87](https://github.com/LECOQQ/qbit-ops/issues/87)) ([b090ad6](https://github.com/LECOQQ/qbit-ops/commit/b090ad6bf82095be56a529e843127dd60a4ae3e9))
* **cli:** print status for bars with bar, waybar and xbar ([#97](https://github.com/LECOQQ/qbit-ops/issues/97)) ([1afad63](https://github.com/LECOQQ/qbit-ops/commit/1afad63f0dc0cb7640b1e6bb55c411a2271b2912))
* **cli:** select unregistered torrents with --unregistered ([#87](https://github.com/LECOQQ/qbit-ops/issues/87)) ([bc0fe34](https://github.com/LECOQQ/qbit-ops/commit/bc0fe34d2a2f4bccf773abedbb1416e59cbdc631))
* **core:** add paths, swarm, queue and limit fields to snapshots ([#86](https://github.com/LECOQQ/qbit-ops/issues/86)) ([dd9afdb](https://github.com/LECOQQ/qbit-ops/commit/dd9afdb29d67c72488198018f1602d7029a97e59))
* explain names discarded data as a possible signal ([#76](https://github.com/LECOQQ/qbit-ops/issues/76)) ([229ad1c](https://github.com/LECOQQ/qbit-ops/commit/229ad1c42fff2a4143fba445adfcd8c373fc2c70))
* give over MCP the command for a new passkey or host ([#289](https://github.com/LECOQQ/qbit-ops/issues/289)) ([2005685](https://github.com/LECOQQ/qbit-ops/commit/2005685f48154dcab1dd5aa2ca5b1ff25d1bb480))
* give the MCP read tools the CLI filters and a sort ([#288](https://github.com/LECOQQ/qbit-ops/issues/288)) ([f837b0d](https://github.com/LECOQQ/qbit-ops/commit/f837b0d04ff4f2022d1ae85fbb09c4020779ef00))
* keep RSS auto-download rules in backups ([#91](https://github.com/LECOQQ/qbit-ops/issues/91)) ([2b487d5](https://github.com/LECOQQ/qbit-ops/commit/2b487d5692fe2908f58c398d0425ab145b032b3c))
* keep the tracker health of a torrent completed from disk ([#231](https://github.com/LECOQQ/qbit-ops/issues/231)) ([ab71076](https://github.com/LECOQQ/qbit-ops/commit/ab710764fb19c9b61e18dc19a19f65b8e64201ca))
* lead explain torrent with the answer on each surface ([#231](https://github.com/LECOQQ/qbit-ops/issues/231)) ([08b4e9d](https://github.com/LECOQQ/qbit-ops/commit/08b4e9de7468a0c55f79a7a069e01bb15b4d4951))
* let an agent preview and apply bulk actions over MCP ([#289](https://github.com/LECOQQ/qbit-ops/issues/289)) ([8e722ab](https://github.com/LECOQQ/qbit-ops/commit/8e722abe1f0a23128ef5996aafa933eec728c4d7))
* mask URL values in tracker messages ([#231](https://github.com/LECOQQ/qbit-ops/issues/231)) ([a6adafd](https://github.com/LECOQQ/qbit-ops/commit/a6adafdbdcb02325b176a600741071734161ec68))
* **mcp:** list the server in the MCP registry at each release ([#159](https://github.com/LECOQQ/qbit-ops/issues/159)) ([f280066](https://github.com/LECOQQ/qbit-ops/commit/f280066b987a5fc64118be8478034f61abcc751d))
* name the cause in explain torrent ([#231](https://github.com/LECOQQ/qbit-ops/issues/231)) ([709b877](https://github.com/LECOQQ/qbit-ops/commit/709b8772ab17aaae1bcf5e069a9539e7d2494aa7))
* name the piped passkey flag --passkey-stdin everywhere ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([0b9b730](https://github.com/LECOQQ/qbit-ops/commit/0b9b730bee8d180089f9df9949168c981b901228))
* only name a cause the reported figures prove ([#231](https://github.com/LECOQQ/qbit-ops/issues/231)) ([ce204d0](https://github.com/LECOQQ/qbit-ops/commit/ce204d05e3d910647cc3b50f7e252ec3487f608f))
* quote the arguments of a suggested command ([#231](https://github.com/LECOQQ/qbit-ops/issues/231)) ([ec51be8](https://github.com/LECOQQ/qbit-ops/commit/ec51be8e18eac6d53c6230bdfa574ef71302d566))
* read the password from a command ([#105](https://github.com/LECOQQ/qbit-ops/issues/105)) ([7c1619c](https://github.com/LECOQQ/qbit-ops/commit/7c1619c87d9eeaf1d8b323a74e6fb79458079f57))
* replace a passkey wherever tracker URLs hold it ([#232](https://github.com/LECOQQ/qbit-ops/issues/232)) ([3d102c6](https://github.com/LECOQQ/qbit-ops/commit/3d102c61f0a74ae640c16d88cd51d6a1c879d54f))
* select torrents by their swarm seeder count ([#96](https://github.com/LECOQQ/qbit-ops/issues/96)) ([3017db4](https://github.com/LECOQQ/qbit-ops/commit/3017db445511cb7b2757d73d037a2942048efc39))
* **selection:** resolve a list of torrent hashes ([#113](https://github.com/LECOQQ/qbit-ops/issues/113)) ([e4cc63b](https://github.com/LECOQQ/qbit-ops/commit/e4cc63bb8a07550552983291c6e708834d544380))
* show the buffer per tracker in trackers list ([#81](https://github.com/LECOQQ/qbit-ops/issues/81)) ([04b22a0](https://github.com/LECOQQ/qbit-ops/commit/04b22a08ab9f3c2cded3d8d38ca73833669de01a))
* show wasted data and select torrents by it ([#76](https://github.com/LECOQQ/qbit-ops/issues/76)) ([889e56b](https://github.com/LECOQQ/qbit-ops/commit/889e56bc412dc16c198075487c666d18afe81746))
* **torrents:** act on a list of hashes with --hashes-from ([#113](https://github.com/LECOQQ/qbit-ops/issues/113)) ([8896184](https://github.com/LECOQQ/qbit-ops/commit/889618488f47c1f6d318af867ecf7657228088c9))
* **torrents:** keep files other torrents use on delete ([#86](https://github.com/LECOQQ/qbit-ops/issues/86)) ([de11986](https://github.com/LECOQQ/qbit-ops/commit/de1198652d444cfaccaf94ccf11443c082222074))
* **torrents:** list one line per torrent for pickers ([#113](https://github.com/LECOQQ/qbit-ops/issues/113)) ([794a207](https://github.com/LECOQQ/qbit-ops/commit/794a2073c6650ca4a235a425082dd758a519aded))
* **torrents:** say how much space a delete frees ([#94](https://github.com/LECOQQ/qbit-ops/issues/94)) ([1922be0](https://github.com/LECOQQ/qbit-ops/commit/1922be0c14f9bbdfdafaaaea282e707750fdb155))
* **torrents:** say when a category change moves files ([#230](https://github.com/LECOQQ/qbit-ops/issues/230)) ([80fd353](https://github.com/LECOQQ/qbit-ops/commit/80fd353a69eb331505843fa7c5e47e704d4f74db))
* total wasted data in stats and status ([#76](https://github.com/LECOQQ/qbit-ops/issues/76)) ([d01d024](https://github.com/LECOQQ/qbit-ops/commit/d01d024a76460c3c7df971888898263de9f39382))
* **trackers:** change trackers for a list of hashes ([#113](https://github.com/LECOQQ/qbit-ops/issues/113)) ([ed63dcf](https://github.com/LECOQQ/qbit-ops/commit/ed63dcfc7a9498a568118d1acb5dab631474a0c9))
* **transfer:** give back only settings still left as written ([#32](https://github.com/LECOQQ/qbit-ops/issues/32)) ([f15e75d](https://github.com/LECOQQ/qbit-ops/commit/f15e75d52fcfd0fdf1687dcb6cbaf4eced11b898))
* **tui:** name the repository in help and after first setup ([8cfbebd](https://github.com/LECOQQ/qbit-ops/commit/8cfbebdc741ff1cf51a12f8719ecc3c9e23a2fe9))
* **tui:** open help with F1 and search with a comma ([#104](https://github.com/LECOQQ/qbit-ops/issues/104)) ([91b81ec](https://github.com/LECOQQ/qbit-ops/commit/91b81ec3900bfd72fb37aa52c4e7c42ef2d9725f))


### Bug Fixes

* **backup:** compare category and tags, refuse bad files early ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([5854e35](https://github.com/LECOQQ/qbit-ops/commit/5854e35ea7cdc2c9988e9e86762de3cde657f28e))
* **backup:** show long values and lone surrogates in diff ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([b63d9a4](https://github.com/LECOQQ/qbit-ops/commit/b63d9a4dbe49a063cb6b78bd02efe28bbf8d427c))
* blame QBIT_HOST only when the address cannot be read ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([d185f49](https://github.com/LECOQQ/qbit-ops/commit/d185f49aa918ffab210e686833a735128932dfee))
* build the client from the settings whose host is shown ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([18fc540](https://github.com/LECOQQ/qbit-ops/commit/18fc540eb7cb79f1e0c768363ae052591d841e3d))
* call the overview size the total size ([#295](https://github.com/LECOQQ/qbit-ops/issues/295)) ([4b4be19](https://github.com/LECOQQ/qbit-ops/commit/4b4be1976d84685e5012e0023bfc7203f58a27d0))
* check a tracker host before the SDK can quote it ([#289](https://github.com/LECOQQ/qbit-ops/issues/289)) ([10a6389](https://github.com/LECOQQ/qbit-ops/commit/10a6389b03c7baf7dbdb790c936aa0e5a1ec0f41))
* **cli:** check what torrents add takes and shows more strictly ([#107](https://github.com/LECOQQ/qbit-ops/issues/107)) ([aeb6e29](https://github.com/LECOQQ/qbit-ops/commit/aeb6e29cb0a56c6e2295370e55b1e592efc791af))
* **cli:** keep a status line quiet and never show an unread rate ([#97](https://github.com/LECOQQ/qbit-ops/issues/97)) ([cf98b89](https://github.com/LECOQQ/qbit-ops/commit/cf98b8979faf83ef1290aec8014bf8d1083227a2))
* **cli:** never quote a version the library cannot read ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([21304a4](https://github.com/LECOQQ/qbit-ops/commit/21304a45977ef192c4f174d440b2b5bdf1fd4a36))
* **cli:** show a name that cannot be encoded instead of failing ([#86](https://github.com/LECOQQ/qbit-ops/issues/86)) ([c2f5b40](https://github.com/LECOQQ/qbit-ops/commit/c2f5b406bf4cf1cf811483156aa2b603a7e630fe))
* colour only what qbit-ops styles on a terminal ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([4ab033b](https://github.com/LECOQQ/qbit-ops/commit/4ab033be482b9c60ff12f306d14752759f349dce))
* compare a non-ASCII or percent address as written ([#135](https://github.com/LECOQQ/qbit-ops/issues/135)) ([6da0eaa](https://github.com/LECOQQ/qbit-ops/commit/6da0eaa71e9af8e87e709fb6b0455a4ebf3f1d32))
* **completion:** read a damaged cache as empty and repair it ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([14c88bd](https://github.com/LECOQQ/qbit-ops/commit/14c88bdc13f0667ee07eddeeff6c290570b31e67))
* **completion:** skip unprintable names from the first probe ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([bfdac64](https://github.com/LECOQQ/qbit-ops/commit/bfdac64c7d192e216ca095a49c101b07fd006715))
* **config:** ignore a relative XDG_CONFIG_HOME ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([8061f88](https://github.com/LECOQQ/qbit-ops/commit/8061f88e77eb7a7f8e5b14cc4e865b7066b4a5e2))
* **config:** leave aside a file whose host line cannot be read ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([14145d6](https://github.com/LECOQQ/qbit-ops/commit/14145d617ba5237e5573651085fa4b72101f98a2))
* **config:** use nothing from a file written for another host ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([512690f](https://github.com/LECOQQ/qbit-ops/commit/512690f0bebb9a25b8f3639d6bea55f96f9fc1e1))
* **core:** declare the trackers surface and pin public names ([#139](https://github.com/LECOQQ/qbit-ops/issues/139)) ([be52a06](https://github.com/LECOQQ/qbit-ops/commit/be52a06fa33e7a4abec0898e569ff2a8b264124e))
* **core:** keep only the server_state keys the stats read ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([4ff80f1](https://github.com/LECOQQ/qbit-ops/commit/4ff80f1388ca23c4b81e7fa1fc5311490730a119))
* **core:** keep tracker URLs out of the repr of plans and changes ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([8eb5cdb](https://github.com/LECOQQ/qbit-ops/commit/8eb5cdbce733e18930bda07601f0c080e0e9bf30))
* count every line of a hash list ended by carriage returns ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([1199c33](https://github.com/LECOQQ/qbit-ops/commit/1199c3310dd3460bee1412b202c27126c90143ec))
* **deps:** update dependency mcp to v2.4.1 ([b24cd02](https://github.com/LECOQQ/qbit-ops/commit/b24cd02b41296b1ef9ffbff392e87522318a6ffa))
* **deps:** update dependency qbittorrent-api to v2026.12.0 ([dca0229](https://github.com/LECOQQ/qbit-ops/commit/dca0229c728fe978db31dbfcef3d400057e303ea))
* **deps:** update dependency typer to v0.29.4 ([d15dab7](https://github.com/LECOQQ/qbit-ops/commit/d15dab796bed1cd027484d5bc15edc232759f3e3))
* do not probe an instance that has no completion cache key ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([bc8df28](https://github.com/LECOQQ/qbit-ops/commit/bc8df284b1102d0b1bc7179aa3023309acd617a8))
* drop cache keys that are not their own shown address ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([99d3f86](https://github.com/LECOQQ/qbit-ops/commit/99d3f866ad9789c0597d97bbc6eed64b69d891d0))
* end tui on a broken configuration as other commands do ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([7a0bfb2](https://github.com/LECOQQ/qbit-ops/commit/7a0bfb2b21fa38d89d22698823b364534e6113ca))
* end without a message when the reader closes the pipe ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([7801bf1](https://github.com/LECOQQ/qbit-ops/commit/7801bf1612da8e2f8fbc64d583ebfaeb955d0797))
* exit 4 on an unknown qbit-ops-mcp argument ([#289](https://github.com/LECOQQ/qbit-ops/issues/289)) ([7377641](https://github.com/LECOQQ/qbit-ops/commit/7377641a704d9d964be0facfe4cd416c094e24ed))
* exit 4 on usage errors and missing configuration ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([d2d2bee](https://github.com/LECOQQ/qbit-ops/commit/d2d2bee1e0fc503e91045e6636933978f89eb2d9))
* fold questions between words ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([7fa3e4d](https://github.com/LECOQQ/qbit-ops/commit/7fa3e4dd43a9b89967ee0c1e5ee43dcb1d800e26))
* give the position of a decode error, not the bytes read ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([27787cc](https://github.com/LECOQQ/qbit-ops/commit/27787cc238fe5633b194c3b78cce5317d9f4f1ae))
* halt the form on a defect during the connection test ([#135](https://github.com/LECOQQ/qbit-ops/issues/135)) ([b419135](https://github.com/LECOQQ/qbit-ops/commit/b419135a173cdd5ad6bd93530abb592b4335a89e))
* hide tracker keys written outside a full URL ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([7e4da40](https://github.com/LECOQQ/qbit-ops/commit/7e4da402d827ec73dc728a2b3c1a21d12f338089))
* hold requests while the form tries another connection ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([a81f7a6](https://github.com/LECOQQ/qbit-ops/commit/a81f7a675488c9c39325b26ce6aced1c3d6072d5))
* ignore a second press on a window that has left the screen ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([587fef2](https://github.com/LECOQQ/qbit-ops/commit/587fef260a6a65aeb4214e0bbe4520918c3a04ea))
* ignore credentials when comparing an address as written ([#135](https://github.com/LECOQQ/qbit-ops/issues/135)) ([91ccb1c](https://github.com/LECOQQ/qbit-ops/commit/91ccb1c622f2a18141fc543d442095942bda6226))
* **init:** refuse a host that the shell's QBIT_HOST contradicts ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([b4d850e](https://github.com/LECOQQ/qbit-ops/commit/b4d850ee0de9600756f709a2934f86012b1b879f))
* introduce the MCP server with the installed version ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([49bd741](https://github.com/LECOQQ/qbit-ops/commit/49bd74145ad8db84bf7e8d0a992ddddbf514f003))
* judge a host line by where it names the variable ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([0a8d9cb](https://github.com/LECOQQ/qbit-ops/commit/0a8d9cb1531d080a95e5de821ae2b4cff663d8e7))
* judge every QBIT_HOST line and read each env file once ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([a5a257e](https://github.com/LECOQQ/qbit-ops/commit/a5a257ebb33e265e73531f9e191e2f43a2341fe5))
* keep a file's credentials for the host that file names ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([840cc7d](https://github.com/LECOQQ/qbit-ops/commit/840cc7d68570ea1fc2ace127511386ad8094187b))
* keep a name exact in JSON and say why it cannot be sent ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([dac98bc](https://github.com/LECOQQ/qbit-ops/commit/dac98bc4365853395d8a8b8830feced4d9e0aeb4))
* keep a torrent hash whole in result tables ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([2691c30](https://github.com/LECOQQ/qbit-ops/commit/2691c303f4bc815987a3d34cbda69abbdb536f9d))
* keep an announced tracker's identity, refuse only typed ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([5606133](https://github.com/LECOQQ/qbit-ops/commit/560613325da538011747fc745b01eef8507e8468))
* keep connection secrets out of the variables of a write ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([084b7df](https://github.com/LECOQQ/qbit-ops/commit/084b7df4cb09bf067944d0b506e53175a996c5d3))
* keep credentials out of a non-ASCII host comparison ([#135](https://github.com/LECOQQ/qbit-ops/issues/135)) ([c106bd5](https://github.com/LECOQQ/qbit-ops/commit/c106bd5d148a71edc1842d9ba9ab8c539f50fce7))
* keep environment names as the environment holds them ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([cc41353](https://github.com/LECOQQ/qbit-ops/commit/cc41353833d6ed9db61b4ee2121c85fb2f1fcfac))
* keep local paths out of the MCP configuration error ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([bc5d442](https://github.com/LECOQQ/qbit-ops/commit/bc5d4428c37d8fe884e032eecbe8d60a35bab9e7))
* keep short values whole beside a torrent hash ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([f4c8aa8](https://github.com/LECOQQ/qbit-ops/commit/f4c8aa8a823213bf4b96db57800d4e2a2dcc55a7))
* keep the doubt about a move under an unread version rule ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([6c35232](https://github.com/LECOQQ/qbit-ops/commit/6c3523222f908f66c37606b37bcdc559d96d5053))
* keep the other lines of the file when saving a connection ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([f686209](https://github.com/LECOQQ/qbit-ops/commit/f686209578689ec5197cbc5b82f28893c9e15e10))
* keep the server's answer out of transfer errors ([#32](https://github.com/LECOQQ/qbit-ops/issues/32)) ([f223cc2](https://github.com/LECOQQ/qbit-ops/commit/f223cc293048f345ffdb85e8556cc21e568f4e31))
* keep the settings in use until the last request is over ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([927cc62](https://github.com/LECOQQ/qbit-ops/commit/927cc62f3bc08705468e8d27b02dec5c9b01f670))
* keep the settings when the named file cannot be reached ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([87e5f15](https://github.com/LECOQQ/qbit-ops/commit/87e5f159189578f012e2e1dc1786fd0c767d3cc5))
* keep the target of a refused redirect readable ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([770b028](https://github.com/LECOQQ/qbit-ops/commit/770b028791ac6b4f2281ab76bb8df8ade841e833))
* keep the Trackers window footer in view ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([767908b](https://github.com/LECOQQ/qbit-ops/commit/767908b36d7e03fde3411a490b429a309578e6d0))
* label summary tables in plain words ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([135f8c7](https://github.com/LECOQQ/qbit-ops/commit/135f8c768227f7a338d3e51bffcf9c019791bc23))
* leave the login to the refresh, not to a rate sample ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([fbaa59b](https://github.com/LECOQQ/qbit-ops/commit/fbaa59b6ab683a02fc4c04cfc51afc0d088c2691))
* list only the accepted formats in --format help ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([14296b3](https://github.com/LECOQQ/qbit-ops/commit/14296b328e5fb35fefd4ce4c303b1c028ed6b611))
* list the actions a restore failed, and call none restored ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([6b6aa08](https://github.com/LECOQQ/qbit-ops/commit/6b6aa08df42999b4ac71fa707d750b6093f819a9))
* mask a labelled key written with a tab or is: ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([2633c10](https://github.com/LECOQQ/qbit-ops/commit/2633c10a14223fcdd3c5ec253785ad538378ec27))
* mask a schemeless address only when it carries a key ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([8f67276](https://github.com/LECOQQ/qbit-ops/commit/8f6727653b430201e5f1e2987d2305953bd6b723))
* mask what may be a second secret in a URL form ([#232](https://github.com/LECOQQ/qbit-ops/issues/232)) ([69aa615](https://github.com/LECOQQ/qbit-ops/commit/69aa61539ec96fa7c33a9cefa70989bd0b28f7b7))
* match no date bound with a date outside the calendar ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([e0019da](https://github.com/LECOQQ/qbit-ops/commit/e0019da6f562d0cb0081255283feb9930a05c641))
* **mcp:** refuse a filter a selecting tool does not take ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([4a04e0a](https://github.com/LECOQQ/qbit-ops/commit/4a04e0a15a05d9f9003cfd29142bc42034746074))
* **mcp:** refuse an undeclared argument on every tool ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([f0bfb66](https://github.com/LECOQQ/qbit-ops/commit/f0bfb66d3b7e81057538232cbbe2d97cdf08f78d))
* name --hashes-from when no torrent is selected ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([157415a](https://github.com/LECOQQ/qbit-ops/commit/157415a0094d20b642b4adc9225c9dc882724ca4))
* name a failed category or tag action in words ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([302384d](https://github.com/LECOQQ/qbit-ops/commit/302384d0c0896ea00798bba65146948194b7e99d))
* name an HTTP status received while connecting ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([96d9bfb](https://github.com/LECOQQ/qbit-ops/commit/96d9bfbc1fece1d269c553dda5b6fa9559d4e441))
* name in status the instance its client was built for ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([374d3fc](https://github.com/LECOQQ/qbit-ops/commit/374d3fcef1ac7237cd56d5ce14e627ddbbcaff5b))
* name only known parameters of a tracker URL ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([bbe8f68](https://github.com/LECOQQ/qbit-ops/commit/bbe8f686261e37afa675ec3dda4ef7262b8803dc))
* name only the host when the address holds a URL ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([410c074](https://github.com/LECOQQ/qbit-ops/commit/410c0746d08520ee19d429be0107f2cba4a276e0))
* name the fault and its file in the TUI banner ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([1332a9f](https://github.com/LECOQQ/qbit-ops/commit/1332a9fdb49893407313366ab5de8d4d47fc3a8c))
* name the folder and a way out when the file is not written ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([7b3f479](https://github.com/LECOQQ/qbit-ops/commit/7b3f479d9546f6f1ebaeb6f646c16464543b3da7))
* name the host a connection was tried on ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([4e9d2f6](https://github.com/LECOQQ/qbit-ops/commit/4e9d2f6f01dc0b0b6cd97e5f9468b7a723d26d32))
* name the Host header check when a request is answered 401 ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([34dc624](https://github.com/LECOQQ/qbit-ops/commit/34dc624c8fa056af939b8be0a50ef4ac7d22ddc3))
* never list an unreadable tracker total as zero ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([94241b0](https://github.com/LECOQQ/qbit-ops/commit/94241b04a9dd8a9c36f5579e382c20b9b98c95c2))
* never match an address that libraries read differently ([#135](https://github.com/LECOQQ/qbit-ops/issues/135)) ([946a7e7](https://github.com/LECOQQ/qbit-ops/commit/946a7e7a8041a02bd79bd44600b66f1ebc44f54c))
* never name a host the server chose in a failure ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([829a1f7](https://github.com/LECOQQ/qbit-ops/commit/829a1f77e9db3911dd3e107cca8791da6c9533b2))
* never save or index the text shown for an address ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([a0dcc0b](https://github.com/LECOQQ/qbit-ops/commit/a0dcc0b7c9742807ff8a6273c637b0ce4fa00fa2))
* offer only plain names to shell completion ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([12ad379](https://github.com/LECOQQ/qbit-ops/commit/12ad3791bd4a249d19a5d82e822172e1cea30c2d))
* print third-party text literally at every terminal write ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([0dcb2a9](https://github.com/LECOQQ/qbit-ops/commit/0dcb2a9d3b0308b3f526b8480345f9d72afb55c9))
* read a bare IPv6 tracker address as it is written ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([28af527](https://github.com/LECOQQ/qbit-ops/commit/28af52728e2c72c5dfc6586e3a4d13255a8e34e6))
* read a double slash after a tracker host as a path ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([d0f6172](https://github.com/LECOQQ/qbit-ops/commit/d0f61728060bceab7bee6a39b73296d71f643598))
* read a host reference as no assignment of the host ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([8c0c10a](https://github.com/LECOQQ/qbit-ops/commit/8c0c10a2446418b1d07b2a11ace64cda6700c481))
* read a number that is not finite as unknown ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([1a94457](https://github.com/LECOQQ/qbit-ops/commit/1a944570bbedc49858594ca57abb389a99d2b2cd))
* read a number wider than 64 bits as no value ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([b6c73d5](https://github.com/LECOQQ/qbit-ops/commit/b6c73d5359e8c0842ec41d6ea30988a6f746eb04))
* read a tracker address that cannot be parsed ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([f69ddda](https://github.com/LECOQQ/qbit-ops/commit/f69ddda083fac2068ee45ac0c43a9d62abf2e05e))
* read an encoded at sign as an at sign in a shown address ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([46ed468](https://github.com/LECOQQ/qbit-ops/commit/46ed468ddbd1cf1467f590061b621310ec0e9361))
* read an infinite number as unknown ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([c123cea](https://github.com/LECOQQ/qbit-ops/commit/c123cea43ca0ee99333d33652bba76effce500e2))
* redact a usage error, and cut a magnet link from any error ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([a1c63a5](https://github.com/LECOQQ/qbit-ops/commit/a1c63a5d2bd30ecd12082617e12e1c575c9475ed))
* refuse a credential given to an option of torrents add ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([6ad3741](https://github.com/LECOQQ/qbit-ops/commit/6ad37417f9afd0a2c08f7fd9a64e7c676cf30958))
* refuse a hash list cut by a non-blocking standard input ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([a4c1c78](https://github.com/LECOQQ/qbit-ops/commit/a4c1c78343ab4e95cfc4d6fd001db5d3d9d248f5))
* refuse a malformed --target as a usage error ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([110161b](https://github.com/LECOQQ/qbit-ops/commit/110161b441c19c67f9bb92b0b0a52ab873794a32))
* refuse a malformed tracker value as a usage error ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([b442235](https://github.com/LECOQQ/qbit-ops/commit/b4422354beb7da0489a8945b3804e9cf42020d24))
* refuse a text filter given an empty text ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([c12a2fa](https://github.com/LECOQQ/qbit-ops/commit/c12a2fadb47e8d51f550b32760d178feeb5fa718))
* refuse an out of range value as a usage error ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([5727993](https://github.com/LECOQQ/qbit-ops/commit/5727993fb7af7725d00cdc6a76437fabee4216c6))
* refuse extra lines on the replace-passkey stdin ([#232](https://github.com/LECOQQ/qbit-ops/issues/232)) ([73ad00a](https://github.com/LECOQQ/qbit-ops/commit/73ad00aa00ed62b32e92076b5a7cc8e26432d561))
* remove an old passkey URL that cannot be edited ([#232](https://github.com/LECOQQ/qbit-ops/issues/232)) ([4f7f76c](https://github.com/LECOQQ/qbit-ops/commit/4f7f76c436a80adbf25db5299a2523cfb1929f88))
* reopen a seeded-for filter and share the window rule ([#140](https://github.com/LECOQQ/qbit-ops/issues/140)) ([77b1346](https://github.com/LECOQQ/qbit-ops/commit/77b134639243ebe4810d582f035677cac8588946))
* report a configuration error the same way everywhere ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([1f6c790](https://github.com/LECOQQ/qbit-ops/commit/1f6c790acd248d044cb7a9b2079e5b9a5113ade3))
* report a programming error as internal, not as unreachable ([#135](https://github.com/LECOQQ/qbit-ops/issues/135)) ([8b98f1a](https://github.com/LECOQQ/qbit-ops/commit/8b98f1a074aa40084ef2407e09c95b68270f541d))
* report an unknown added date and downloaded count ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([5646494](https://github.com/LECOQQ/qbit-ops/commit/564649448a58a82d752a7544b8b5791f6b379fe1))
* report an unreadable qBittorrent answer as a failed read ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([951efd6](https://github.com/LECOQQ/qbit-ops/commit/951efd6ec47db2681eb29cf704fe805f4e5888d9))
* report credentials or an unread address in doctor CFG003 ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([935391c](https://github.com/LECOQQ/qbit-ops/commit/935391c3dcd029ffb7d70c4524c4e66472bee909))
* report nothing measured when status has no connection ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([83c6968](https://github.com/LECOQQ/qbit-ops/commit/83c69685f309e9398e79695a36c9f17e827ab096))
* report the old passkey a rotation leaves or misses ([#232](https://github.com/LECOQQ/qbit-ops/issues/232)) ([01db378](https://github.com/LECOQQ/qbit-ops/commit/01db3782949f84cea0fabd0d0b1d443a36db53a1))
* require the MCP library release the server is written for ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([c18674c](https://github.com/LECOQQ/qbit-ops/commit/c18674c818d2f69c55d46653e445509408aed0d1))
* resolve a file reference from the shell and that file ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([d15a61f](https://github.com/LECOQQ/qbit-ops/commit/d15a61f965bc27a715a1d6ce96c3ceb48954f1a4))
* restore only what a file still gives after a try ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([1c87bcf](https://github.com/LECOQQ/qbit-ops/commit/1c87bcf7f8b7aba5fed9a5c592f000833f9a2ad3))
* retry over MCP only what another attempt can repair ([#135](https://github.com/LECOQQ/qbit-ops/issues/135)) ([fc1dca3](https://github.com/LECOQQ/qbit-ops/commit/fc1dca3e56de80247a819a66b8809ad24db186bd))
* save from a folder that is gone or cannot be entered ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([da776cf](https://github.com/LECOQQ/qbit-ops/commit/da776cfbe875a13f829ee02263270904e474e42e))
* say a failed add may still have reached qBittorrent ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([4f96474](https://github.com/LECOQQ/qbit-ops/commit/4f964744dad5cb9514e54557edaf9c8ef58adf0c))
* say a failed request in qbit-ops' words ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([3be82cb](https://github.com/LECOQQ/qbit-ops/commit/3be82cbfbe184ed0000ac7b51d5c288e3ab7d216))
* say how far an interrupted passkey change got ([#232](https://github.com/LECOQQ/qbit-ops/issues/232)) ([e60d5b8](https://github.com/LECOQQ/qbit-ops/commit/e60d5b8b05045a714388471cb88d3019a11a4d26))
* say in doctor's table why file credentials are left out ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([2a28210](https://github.com/LECOQQ/qbit-ops/commit/2a282105a9e53c1d70e548509bf31701ba223361))
* say in group help what a group can change ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([6d58260](https://github.com/LECOQQ/qbit-ops/commit/6d582602f04b523dc0210f4b99757013840b1a33))
* say when a completed torrent has unreadable trackers ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([fa2c1df](https://github.com/LECOQQ/qbit-ops/commit/fa2c1dfcfede8acc74081eb18ae6fb8a17dfed45))
* say when half a login leaves a file's key unused ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([1292692](https://github.com/LECOQQ/qbit-ops/commit/129269214545face05e16151f769c45fce5a312d))
* say why a connection form send waits on an abandoned test ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([2e2b09b](https://github.com/LECOQQ/qbit-ops/commit/2e2b09bbb1f9871ff34ea84e5f5a1f863bfb71d2))
* say why an MCP tool call failed ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([df3ad10](https://github.com/LECOQQ/qbit-ops/commit/df3ad102970dbe0426c30447211d175cd6083de5))
* send one login when parallel calls lose the session ([#135](https://github.com/LECOQQ/qbit-ops/issues/135)) ([3b5c858](https://github.com/LECOQQ/qbit-ops/commit/3b5c858b6007a0bad001affab844b2ab522d66db))
* settings are resolved afresh when the connection changes ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([578ed0c](https://github.com/LECOQQ/qbit-ops/commit/578ed0cfb538844c509ccd59d7e170e47f8a2ede))
* show a long path whole in the doctor table ([#203](https://github.com/LECOQQ/qbit-ops/issues/203)) ([22732f4](https://github.com/LECOQQ/qbit-ops/commit/22732f4d7b77fccd998b829b31c69d233a8afdb0))
* show an address whose user or host is named http or https ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([634d444](https://github.com/LECOQQ/qbit-ops/commit/634d44467f38d30a058377d6e8f27f80c0729f5a))
* show bidirectional controls of third-party text ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([88dbaed](https://github.com/LECOQQ/qbit-ops/commit/88dbaed0b2710bbe2b50a809d74d5a5c9a0f5591))
* show control characters of CSV output on a terminal ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([0465d18](https://github.com/LECOQQ/qbit-ops/commit/0465d18cc05f7c1f918d248698b25270fe446f15))
* show every joined address without its credentials ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([cef8c65](https://github.com/LECOQQ/qbit-ops/commit/cef8c65a20256a253eafccde041ad730e5abeac0))
* show only scheme, host, port and path of an address ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([87af840](https://github.com/LECOQQ/qbit-ops/commit/87af840342526015b8f3f6207a2a4bc461e78409))
* show only the address of the configured host ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([cd62ae3](https://github.com/LECOQQ/qbit-ops/commit/cd62ae3d9af056b7b22b30bf59f966ab03c1eb39))
* show the same explain evidence in the CLI and the TUI ([#140](https://github.com/LECOQQ/qbit-ops/issues/140)) ([f4b138b](https://github.com/LECOQQ/qbit-ops/commit/f4b138b7dc3f532972888e0ac37b63f8a495713e))
* show what init tests and what doctor says about an address ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([15028b7](https://github.com/LECOQQ/qbit-ops/commit/15028b7de9b71d236d423503fb5fd549060f1893))
* show what is approved and send it where it was planned ([#289](https://github.com/LECOQQ/qbit-ops/issues/289)) ([f523900](https://github.com/LECOQQ/qbit-ops/commit/f523900bd0ab71df10ea1008af1f7f5816324c44))
* stop at a login refused on an open session ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([f0273d8](https://github.com/LECOQQ/qbit-ops/commit/f0273d8badd382fb067115fcc854a548f4841c99))
* strip only the schemes the library reads from the host ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([a45a489](https://github.com/LECOQQ/qbit-ops/commit/a45a48955a0c1914ab7a0d843da510e4c32b4c18))
* tell apart the answers that refuse a connection ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([0a80816](https://github.com/LECOQQ/qbit-ops/commit/0a8081634aaa17fcc446e5d82138c9ddd9da3f07))
* the connection form tries a new instance with fresh settings ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([6de208d](https://github.com/LECOQQ/qbit-ops/commit/6de208db796977e59a57f7f4c065fbb070c8a339))
* tighten passkey word bounds and apply failures ([#232](https://github.com/LECOQQ/qbit-ops/issues/232)) ([3734974](https://github.com/LECOQQ/qbit-ops/commit/3734974c9d41c87edeab5377f2e2dd2993f08a68))
* **torrents:** always show the shared-files override ([#86](https://github.com/LECOQQ/qbit-ops/issues/86)) ([ffc91b0](https://github.com/LECOQQ/qbit-ops/commit/ffc91b0e3570f1bbe3db3dc5fb93d90302dce24c))
* **torrents:** claim no freed space after a partial delete ([#94](https://github.com/LECOQQ/qbit-ops/issues/94)) ([bed836f](https://github.com/LECOQQ/qbit-ops/commit/bed836fe9775e602f04a908993560fb651bd82ed))
* **torrents:** claim no unmoved file on a setting left unread ([#230](https://github.com/LECOQQ/qbit-ops/issues/230)) ([d8699e2](https://github.com/LECOQQ/qbit-ops/commit/d8699e2cc427f740def22a8d6de8d3a78d198099))
* **torrents:** drop stopped torrents from seeding and downloading ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([61a9523](https://github.com/LECOQQ/qbit-ops/commit/61a952332797b64201a44c504ae57a720e824500))
* **torrents:** keep a kept torrent's files from the selection too ([#86](https://github.com/LECOQQ/qbit-ops/issues/86)) ([a8b2a03](https://github.com/LECOQQ/qbit-ops/commit/a8b2a0313503310ab994b294e2e9d8fdef094539))
* **torrents:** keep files a file list may lead out of its folder ([#86](https://github.com/LECOQQ/qbit-ops/issues/86)) ([86f08cc](https://github.com/LECOQQ/qbit-ops/commit/86f08cc47e9c0477f5f2704a5e27700a39bcf27e))
* **torrents:** keep files when a path or listing cannot be trusted ([#86](https://github.com/LECOQQ/qbit-ops/issues/86)) ([5c42aa2](https://github.com/LECOQQ/qbit-ops/commit/5c42aa2a43582fb2a641a227f4616bff49bea554))
* **torrents:** say what left when a delete fails between calls ([#86](https://github.com/LECOQQ/qbit-ops/issues/86)) ([0d2a948](https://github.com/LECOQQ/qbit-ops/commit/0d2a9481be08596b333a9407a9bc86167aee6a51))
* **torrents:** say when freed space is unknown or may be higher ([#94](https://github.com/LECOQQ/qbit-ops/issues/94)) ([ed86475](https://github.com/LECOQQ/qbit-ops/commit/ed86475939444674dfaca9e8eae248aa5473a8ee))
* **torrents:** say why files are kept and bound the sharers ([#86](https://github.com/LECOQQ/qbit-ops/issues/86)) ([efdaea5](https://github.com/LECOQQ/qbit-ops/commit/efdaea5d2f7de6bae7ba9ee7ab9d0e3d51223480))
* **torrents:** send start and resume to errored torrents ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([d3dde76](https://github.com/LECOQQ/qbit-ops/commit/d3dde766aeaee6b1f1ff474942d16d8b9e013de7))
* try a connection with only the settings its save keeps ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([cd50e65](https://github.com/LECOQQ/qbit-ops/commit/cd50e65520518376e71c364778c9ba5984d69988))
* try a connection with what the files give at that moment ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([2c49d19](https://github.com/LECOQQ/qbit-ops/commit/2c49d197554e4e3a434f1db1b4d0e913ea2d2442))
* try the instance in use with its own settings ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([af88fc1](https://github.com/LECOQQ/qbit-ops/commit/af88fc14120915d4ec43d4b29fa5e148ed3f6e91))
* **tui:** act on enter after the keys typed before it ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([e352137](https://github.com/LECOQQ/qbit-ops/commit/e3521373bfbee1fe9f573b79b5803ffc9bfea612))
* **tui:** aim every preview from a fresh read of the library ([#136](https://github.com/LECOQQ/qbit-ops/issues/136)) ([2583fb2](https://github.com/LECOQQ/qbit-ops/commit/2583fb2ef8b244b37f2661bb19dc93b47fea84ff))
* **tui:** close the gaps left in the connection state ([#135](https://github.com/LECOQQ/qbit-ops/issues/135)) ([c5bb0ed](https://github.com/LECOQQ/qbit-ops/commit/c5bb0edfaadcfaf683042dbc32560cb0ef5a2f42))
* **tui:** count a name's cells with the characters before them ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([50e7ad5](https://github.com/LECOQQ/qbit-ops/commit/50e7ad580dca577f507a9d630c73e1f73391ed7d))
* **tui:** count edited fields in the filters footer ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([39ae047](https://github.com/LECOQQ/qbit-ops/commit/39ae047e467784580ecdbb10665e1e1238b47a3a))
* **tui:** drop the old instance's tracker details on ctrl+o ([#135](https://github.com/LECOQQ/qbit-ops/issues/135)) ([851e29a](https://github.com/LECOQQ/qbit-ops/commit/851e29a11bfc79385d4dfe92a3be2a6c9aa1a89a))
* **tui:** keep a reopened date filter on its bounds ([#140](https://github.com/LECOQQ/qbit-ops/issues/140)) ([fc134bf](https://github.com/LECOQQ/qbit-ops/commit/fc134bfe906d93a1f5ac9dbf9e71bf4624c0d52e))
* **tui:** keep each connection's client, label and login apart ([#135](https://github.com/LECOQQ/qbit-ops/issues/135)) ([fc4bbe2](https://github.com/LECOQQ/qbit-ops/commit/fc4bbe2e4839b4446bcea50009840682da629630))
* **tui:** keep the apply result when the help covers its preview ([#104](https://github.com/LECOQQ/qbit-ops/issues/104)) ([3075026](https://github.com/LECOQQ/qbit-ops/commit/307502607ed160f5d938252088b70160ff7667c7))
* **tui:** keep the category suggestion after typed-ahead enter ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([322a4c3](https://github.com/LECOQQ/qbit-ops/commit/322a4c3e75e471f0b73b269b4a48f394c98b50ab))
* **tui:** keep the screen when an answer cannot be read ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([c030dc5](https://github.com/LECOQQ/qbit-ops/commit/c030dc562f97ec39e9b6e259c24f3ab516d1a79b))
* **tui:** keep the typed text of every filter field ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([9120566](https://github.com/LECOQQ/qbit-ops/commit/91205661cba12a10ce5ba5e406fee8653c5b2236))
* **tui:** let one table rule each connection state ([#135](https://github.com/LECOQQ/qbit-ops/issues/135)) ([91f5b21](https://github.com/LECOQQ/qbit-ops/commit/91f5b21359d74d6f2fc3ae0aa61ee49ca0f8a96d))
* **tui:** let Static wrap the help note sentence ([0f44d39](https://github.com/LECOQQ/qbit-ops/commit/0f44d3972d9f9929c91fff7b0ca2a6b2a9012610))
* **tui:** no missing-category verdict once creation is checked ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([1c667c7](https://github.com/LECOQQ/qbit-ops/commit/1c667c7318c26bfde4231b4319c71d510b12a285))
* **tui:** open nothing when a preview read lands after closing ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([1539302](https://github.com/LECOQQ/qbit-ops/commit/15393029685b61eb6640a20e5a23032ca269d78c))
* **tui:** open the form when the current folder is gone ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([34b0b55](https://github.com/LECOQQ/qbit-ops/commit/34b0b55acdf75bc61df362aa6c79657a59f2f4c8))
* **tui:** print no local variables in a crash trace ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([4dc736c](https://github.com/LECOQQ/qbit-ops/commit/4dc736c59d94edceb15a8e8d055077458c5db97c))
* **tui:** read a page on the login as no answer ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([2da9872](https://github.com/LECOQQ/qbit-ops/commit/2da987277be7839aecb6a41ef2a0a41e8fc6aac4))
* **tui:** refuse a connection the shell's host contradicts ([#135](https://github.com/LECOQQ/qbit-ops/issues/135)) ([b212323](https://github.com/LECOQQ/qbit-ops/commit/b212323ff24730f71b8057f0f63072ae95a1ad7e))
* **tui:** reread category and tag lists after a reconnection ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([dd6a75c](https://github.com/LECOQQ/qbit-ops/commit/dd6a75cf7fae6032e0f5a66b2bad05db8853eb5f))
* **tui:** say in the setup form why file credentials are left out ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([b268848](https://github.com/LECOQQ/qbit-ops/commit/b26884867697fd84817507f99aa3c50acf6df48e))
* **tui:** say one filter applied in the singular ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([c8c7577](https://github.com/LECOQQ/qbit-ops/commit/c8c7577d8cfa674f52e058d5fff97bb5eaa7161c))
* **tui:** say when the proposed host comes from the folder .env ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([dd1f3be](https://github.com/LECOQQ/qbit-ops/commit/dd1f3be9c747bc067cc29d0af54eb01bd47ea531))
* warn about a host without a scheme that did connect ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([08b5676](https://github.com/LECOQQ/qbit-ops/commit/08b56766b859687f9a0b60f6686ddfa8afb8d7c1))
* warn on userinfo in an address that cannot be shown ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([ccceb98](https://github.com/LECOQQ/qbit-ops/commit/ccceb98a7495f49a2698d68ddb20d4f0a29c2188))
* warn when trackers replace drops a tracker key ([#296](https://github.com/LECOQQ/qbit-ops/issues/296)) ([4c4821f](https://github.com/LECOQQ/qbit-ops/commit/4c4821ffc6617b8af33fdea6a684d7fd3e84e720))
* **windows:** write private files where os.fchmod is missing ([#203](https://github.com/LECOQQ/qbit-ops/issues/203)) ([e45337f](https://github.com/LECOQQ/qbit-ops/commit/e45337fe8cb710819110c8eccb984bcfe8c36cae))
* word a failed request the same way everywhere ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([c717fe5](https://github.com/LECOQQ/qbit-ops/commit/c717fe57dbbcc0c3b6d981fb9a37cbb58f1465b1))
* word the category, tag and rate refusals in the core ([#140](https://github.com/LECOQQ/qbit-ops/issues/140)) ([9984ff9](https://github.com/LECOQQ/qbit-ops/commit/9984ff91dc25e6a2b5ef4dc303ccd3c7a5be9c8c))
* word the live category verdict as the core refusal ([#140](https://github.com/LECOQQ/qbit-ops/issues/140)) ([f1e8163](https://github.com/LECOQQ/qbit-ops/commit/f1e81630ad187259226706fe42c8de3dcb19c7ec))
* wrap a long torrent name in linear time ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([5537327](https://github.com/LECOQQ/qbit-ops/commit/55373272a56dbeccb63c580face2963b0778d9a2))
* write commands that cmd reads like the other shells ([#289](https://github.com/LECOQQ/qbit-ops/issues/289)) ([eb4263f](https://github.com/LECOQQ/qbit-ops/commit/eb4263f3b0aae35bb90f3f64adb5aa95e00b6e26))
* write the enter key in the help as every other hint does ([#140](https://github.com/LECOQQ/qbit-ops/issues/140)) ([b3592ec](https://github.com/LECOQQ/qbit-ops/commit/b3592ec8a1b4477c06c073ba09de6a9f6644d86b))


### Performance Improvements

* build each snapshot once per TUI refresh ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([35cdec2](https://github.com/LECOQQ/qbit-ops/commit/35cdec2adccb8c62057e27ad50bbc257416f8efc))
* **cli:** read the torrent list alone on long watch intervals ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([84fe4cc](https://github.com/LECOQQ/qbit-ops/commit/84fe4cc973bb9ca717b9e1c4f69d17446113e67a))
* **stats:** read an unfiltered library in one call ([#136](https://github.com/LECOQQ/qbit-ops/issues/136)) ([b4ffd38](https://github.com/LECOQQ/qbit-ops/commit/b4ffd38093e5253daead7c4105b4151e30b5bffe))
* **status:** follow sync_maindata deltas in status --watch ([#136](https://github.com/LECOQQ/qbit-ops/issues/136)) ([e059cff](https://github.com/LECOQQ/qbit-ops/commit/e059cff08f02ceaed012c8cefb9bd5875766ce21))
* **trackers:** read trackers with the library, not per torrent ([#136](https://github.com/LECOQQ/qbit-ops/issues/136)) ([c3447b2](https://github.com/LECOQQ/qbit-ops/commit/c3447b2ce299ebc82af177ac4964e5cc2a0ab2c4))
* **tui:** keep the library from sync_maindata deltas ([#136](https://github.com/LECOQQ/qbit-ops/issues/136)) ([7b632f8](https://github.com/LECOQQ/qbit-ops/commit/7b632f802bb1f41ca7d215c59cd74891bbdea332))
* **tui:** wrap long names in cells and in linear time ([#136](https://github.com/LECOQQ/qbit-ops/issues/136)) ([e427dad](https://github.com/LECOQQ/qbit-ops/commit/e427dad7af3f35647b922c9f9e9b449e450a29b5))


### Documentation

* add a recipe to connect an agent over MCP ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([9e4357a](https://github.com/LECOQQ/qbit-ops/commit/9e4357a41076c3fb1955d2956e569e59cd0dd969))
* add MCP changes and tracker commands to the recipe ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([f4dc434](https://github.com/LECOQQ/qbit-ops/commit/f4dc434e0ecf80f22788b8d7ce8f51ff89e7a814))
* add seven recipes, in English and in French ([18713f9](https://github.com/LECOQQ/qbit-ops/commit/18713f91be099ac0adde2502e9dd54f07bde7188))
* add the magnet and launcher recipes ([#115](https://github.com/LECOQQ/qbit-ops/issues/115)) ([0b70db1](https://github.com/LECOQQ/qbit-ops/commit/0b70db10628270cefbc34829878786029e699211))
* bound the usage exit code to what the parser refuses ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([2835260](https://github.com/LECOQQ/qbit-ops/commit/283526069dd1177709843828a13c7a2c40fa44bd))
* build a project site from docs/ ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([72b86d0](https://github.com/LECOQQ/qbit-ops/commit/72b86d078e39233931258577e8773af52eba5a2f))
* complete the MCP recipe after review ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([861fd67](https://github.com/LECOQQ/qbit-ops/commit/861fd67d6ccb60c36e99f6ef74c253f35419bc13))
* correct stale comments across the application layer ([#147](https://github.com/LECOQQ/qbit-ops/issues/147)) ([86d4a97](https://github.com/LECOQQ/qbit-ops/commit/86d4a972d033cc5539c4ea354b67ea618f4b2879))
* correct stale docstrings and comments in the TUI and MCP ([#147](https://github.com/LECOQQ/qbit-ops/issues/147)) ([fa0e095](https://github.com/LECOQQ/qbit-ops/commit/fa0e0954f97f92eea05fb6bc98ac64d87b2c5d52))
* correct the CLI help texts ([#147](https://github.com/LECOQQ/qbit-ops/issues/147)) ([6f6fe0b](https://github.com/LECOQQ/qbit-ops/commit/6f6fe0b7caf6ad9f0611de0d300718c6b1d20cf9))
* correct the docstrings of the application layer ([#147](https://github.com/LECOQQ/qbit-ops/issues/147)) ([b23b866](https://github.com/LECOQQ/qbit-ops/commit/b23b86674a28680a7b93d09956dfdcdda7a15859))
* correct the docstrings of the core library ([#147](https://github.com/LECOQQ/qbit-ops/issues/147)) ([fc534a8](https://github.com/LECOQQ/qbit-ops/commit/fc534a845aaf5fe29ebe2e7972081ead139afc7a))
* correct two statements about an address that is not shown ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([7f9db85](https://github.com/LECOQQ/qbit-ops/commit/7f9db8520aff42fa71a4d306d62f447ef556f136))
* cover RSS rules, seeder bounds and the menu bar in recipes ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([0a8cba0](https://github.com/LECOQQ/qbit-ops/commit/0a8cba0e8bcd3fc3f423041ac5dcfcd28754e3e3))
* cover the manual tap bump and its usual refusals ([#121](https://github.com/LECOQQ/qbit-ops/issues/121)) ([f809338](https://github.com/LECOQQ/qbit-ops/commit/f8093385d26c50c8b13b05939391a3459c9638e3))
* describe --unregistered and its explanations ([#87](https://github.com/LECOQQ/qbit-ops/issues/87)) ([c71a651](https://github.com/LECOQQ/qbit-ops/commit/c71a65108369c1993bf8a70aae097838cda26498))
* describe the buffer column of trackers list ([#81](https://github.com/LECOQQ/qbit-ops/issues/81)) ([190bdb8](https://github.com/LECOQQ/qbit-ops/commit/190bdb86052e7185e98f10cde3ad6e8952ac98f0))
* describe the new release, secret and scan checks ([#143](https://github.com/LECOQQ/qbit-ops/issues/143)) ([534214e](https://github.com/LECOQQ/qbit-ops/commit/534214ec99cf92a6f3b16495166ac7ec827236bd))
* describe the RSS rules of backups ([#91](https://github.com/LECOQQ/qbit-ops/issues/91)) ([9b0ccb8](https://github.com/LECOQQ/qbit-ops/commit/9b0ccb868c079e7a76235ee02f4fde7062f3ee1e))
* describe the stalled torrent recording exactly ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([c4ad141](https://github.com/LECOQQ/qbit-ops/commit/c4ad141343e5c08d7f08d37d829dee11bc584ba1))
* describe wasted data and where it is unavailable ([#76](https://github.com/LECOQQ/qbit-ops/issues/76)) ([5564102](https://github.com/LECOQQ/qbit-ops/commit/55641028d6f500a131ba6adbe4da530d64f168ce))
* describe what delete with data keeps ([#86](https://github.com/LECOQQ/qbit-ops/issues/86)) ([c8a9897](https://github.com/LECOQQ/qbit-ops/commit/c8a98979fa8ad63f7f9eb10e6102261db2fd209e))
* document acting on a list of hashes ([#113](https://github.com/LECOQQ/qbit-ops/issues/113)) ([063d846](https://github.com/LECOQQ/qbit-ops/commit/063d84651d5b468a48f6e39577cdd47b9fa5d8b5))
* document the newest Python target and scanner skips ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([f3a46c5](https://github.com/LECOQQ/qbit-ops/commit/f3a46c59a97e131fd1f3b7f1bcda87e8b15e0f58))
* document the password command ([#105](https://github.com/LECOQQ/qbit-ops/issues/105)) ([880a140](https://github.com/LECOQQ/qbit-ops/commit/880a140705ef035cc1c83d6d1313ca90ad63f274))
* draw how MCP, passkeys, trackers and moves work ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([e5cb9b4](https://github.com/LECOQQ/qbit-ops/commit/e5cb9b4fa2b4d33e6510873d42d3eeaa29c01b40))
* drop a refused example from start --completed ([#147](https://github.com/LECOQQ/qbit-ops/issues/147)) ([497d8a4](https://github.com/LECOQQ/qbit-ops/commit/497d8a4e2c7aca0964f3942caae980d0264ae4c7))
* drop the demo link to an ignored folder ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([24590b5](https://github.com/LECOQQ/qbit-ops/commit/24590b5508ed643178daefa4786aeeb37d899d12))
* drop the roadmap and the backlog ([#83](https://github.com/LECOQQ/qbit-ops/issues/83)) ([0d65dbc](https://github.com/LECOQQ/qbit-ops/commit/0d65dbc2e401b0117bc93353460b0b3f158bc2c6))
* film the terminal stories in a landscape window ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([63e88e0](https://github.com/LECOQQ/qbit-ops/commit/63e88e025848294d163675f61ed3cc1c5c50a6c7))
* film the terminal stories in a larger font ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([543e886](https://github.com/LECOQQ/qbit-ops/commit/543e886d67d6028daaebda36257133204b8c8d02))
* fix the import caption of the new machine drawings ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([dd4e9d2](https://github.com/LECOQQ/qbit-ops/commit/dd4e9d2a19095a76ba021dd64854f67219195049))
* give --dry-run one help text on every command ([#147](https://github.com/LECOQQ/qbit-ops/issues/147)) ([643b379](https://github.com/LECOQQ/qbit-ops/commit/643b379e629a9e20faed7d1f4a84346c46b0fee6))
* give each reference page a title and a description ([b24ceb0](https://github.com/LECOQQ/qbit-ops/commit/b24ceb0be7b740aaa732d875045238bfcd8bb0d0))
* give the default request timeout of the library ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([b135de2](https://github.com/LECOQQ/qbit-ops/commit/b135de2a8071970780be64645340bd014987179d))
* give the tap recovery in its order and name the right jobs ([#121](https://github.com/LECOQQ/qbit-ops/issues/121)) ([2ad3e6a](https://github.com/LECOQQ/qbit-ops/commit/2ad3e6ab05db688f730340e5d183ce602e652e06))
* help of replace-passkey asks for a list file ([#113](https://github.com/LECOQQ/qbit-ops/issues/113)) ([07374ae](https://github.com/LECOQQ/qbit-ops/commit/07374aec2f47239294ec08d39976b31190e328e6))
* **install:** say how qbit-ops runs on Windows ([#203](https://github.com/LECOQQ/qbit-ops/issues/203)) ([46c2c4d](https://github.com/LECOQQ/qbit-ops/commit/46c2c4dad996cb887885350cf21402fa78fecf5a))
* keep French punctuation off line starts in the recipes ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([8c6f339](https://github.com/LECOQQ/qbit-ops/commit/8c6f33981c6e0688880926d450dd0ce6003a204a))
* keep the status last in the Alfred list ([#115](https://github.com/LECOQQ/qbit-ops/issues/115)) ([089191a](https://github.com/LECOQQ/qbit-ops/commit/089191a68fd32cacafd1549b9406e0e6be29fd74))
* limit the status error contract to a single run ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([1ac61fa](https://github.com/LECOQQ/qbit-ops/commit/1ac61fa693f4203338097712f30fcd4bd2e52841))
* link the agent recipe from the READMEs and home pages ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([8aeaeae](https://github.com/LECOQQ/qbit-ops/commit/8aeaeaef44749906350be2bfbb3d417e67e49a7c))
* list status and explain in the public library surface ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([420bbf9](https://github.com/LECOQQ/qbit-ops/commit/420bbf99588f4cfedb38643b1b0e93c871cde349))
* list the stalled rules in the order they run ([#231](https://github.com/LECOQQ/qbit-ops/issues/231)) ([2d3219c](https://github.com/LECOQQ/qbit-ops/commit/2d3219c3828d08feabc8640ecef603d83f5177e8))
* list the swarm filters and the menu bar on the site home ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([3d709af](https://github.com/LECOQQ/qbit-ops/commit/3d709af54b4972fa9024d1fbf28d3ee37de937ec))
* mark the French README as matching the passkey section ([#232](https://github.com/LECOQQ/qbit-ops/issues/232)) ([7d47def](https://github.com/LECOQQ/qbit-ops/commit/7d47def5c5a70aa8d5fdeb66403649d7918c1439))
* match the recipe videos to their new frames ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([d558acf](https://github.com/LECOQQ/qbit-ops/commit/d558acf11367e109366c19825c772eeccf01463c))
* mention the lost key warning of trackers replace ([#296](https://github.com/LECOQQ/qbit-ops/issues/296)) ([408904e](https://github.com/LECOQQ/qbit-ops/commit/408904e11fadc55ff372381e95c0febe974e60cc))
* name all three openings of the TUI connection form ([#147](https://github.com/LECOQQ/qbit-ops/issues/147)) ([42f9187](https://github.com/LECOQQ/qbit-ops/commit/42f9187a683c8f58ccde912597748b83f464c316))
* name the local bindings the measure guard does not see ([#137](https://github.com/LECOQQ/qbit-ops/issues/137)) ([456af46](https://github.com/LECOQQ/qbit-ops/commit/456af46236603608c7c8a9787319b3e0ee9d17d2))
* name the password command variable as a shell login ([#105](https://github.com/LECOQQ/qbit-ops/issues/105)) ([9d74cbb](https://github.com/LECOQQ/qbit-ops/commit/9d74cbb7ac1cd568e21709e781da57e7b34452e5))
* name the recipes in the README, and declare the site ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([85c8046](https://github.com/LECOQQ/qbit-ops/commit/85c804689b827999dbee265425d6348acef705e7))
* pick torrents from a list in the README ([#115](https://github.com/LECOQQ/qbit-ops/issues/115)) ([5c77b0e](https://github.com/LECOQQ/qbit-ops/commit/5c77b0e0adc14d4d868f334f5c3dc8778278c69d))
* play the terminal recordings on a desktop scene ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([27258a9](https://github.com/LECOQQ/qbit-ops/commit/27258a99f8d6a8925ab0c21c7cfdb66703a473e0))
* point first contributors to good first issues and Up For Grabs ([350f34f](https://github.com/LECOQQ/qbit-ops/commit/350f34fc20d508a94cfc0031acbd9190b52a675d))
* point the README and PyPI to the project site ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([dddfa86](https://github.com/LECOQQ/qbit-ops/commit/dddfa861616b8cc485fc71e9d8f4d107fbb50d26))
* publish the free space recording ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([72d25ef](https://github.com/LECOQQ/qbit-ops/commit/72d25ef64c40bd00c6eb0d834d6748548c66a212))
* publish the terminal recordings and new TUI captures ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([86b74a9](https://github.com/LECOQQ/qbit-ops/commit/86b74a9e9c410820868d6652fe5d3354f186ffb5))
* refresh the TUI captures and the social card ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([7d09afa](https://github.com/LECOQQ/qbit-ops/commit/7d09afafb05588da5ef0adaeb15cc8a5e3a3e3f1))
* reword four French recipe sentences ([#115](https://github.com/LECOQQ/qbit-ops/issues/115)) ([03d3710](https://github.com/LECOQQ/qbit-ops/commit/03d37108083d6f3a28cae2f32ac096c8f4c7f63e))
* reword the diagram captions ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([1ca54a6](https://github.com/LECOQQ/qbit-ops/commit/1ca54a6c6d25b28e0c198aa8c07889a7a9c9f970))
* rotate a passkey without typing a URL shape ([#115](https://github.com/LECOQQ/qbit-ops/issues/115)) ([ba2f5e9](https://github.com/LECOQQ/qbit-ops/commit/ba2f5e9f425bf49e9c819e7e6da3a6e0e0693f14))
* say a partial failure can write its JSON result ([#94](https://github.com/LECOQQ/qbit-ops/issues/94)) ([9c275bf](https://github.com/LECOQQ/qbit-ops/commit/9c275bf0d31bb0ec10e45027e5e9d7114d3d3c35))
* say an import error type does not tell a timeout apart ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([0c3d95f](https://github.com/LECOQQ/qbit-ops/commit/0c3d95f969eddd798836adf6792453b095373c32))
* say check-version reads the registry entry too ([#159](https://github.com/LECOQQ/qbit-ops/issues/159)) ([301dd71](https://github.com/LECOQQ/qbit-ops/commit/301dd7115a2f29afe1c7a0e737c2659aa78bc24b))
* say how the published terminal videos are filmed ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([791e250](https://github.com/LECOQQ/qbit-ops/commit/791e250d174659d56320d86b966b824251cdc14f))
* say that saving the connection form replaces the file ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([79986de](https://github.com/LECOQQ/qbit-ops/commit/79986de3ee7bc4601aadeae7530b8ad18c93cffd))
* say the connection form names a folder .env host ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([fd4530e](https://github.com/LECOQQ/qbit-ops/commit/fd4530e53010bcea369c446d6f4a26159fe020f9))
* say the MCP server changes nothing unless allowed ([#289](https://github.com/LECOQQ/qbit-ops/issues/289)) ([29b916a](https://github.com/LECOQQ/qbit-ops/commit/29b916a120e7d4519ff351b94c9151b4fda15d51))
* say the passkey GIF of the READMEs is framed apart ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([59c64be](https://github.com/LECOQQ/qbit-ops/commit/59c64beccf321646b8bf935ad05506468d68a2a4))
* say the published terminal videos are framed ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([c62424a](https://github.com/LECOQQ/qbit-ops/commit/c62424a89909ce1a1c6ce9a855a819e02eafe0df))
* say the seeder bounds need a tracker report ([#96](https://github.com/LECOQQ/qbit-ops/issues/96)) ([79565b2](https://github.com/LECOQQ/qbit-ops/commit/79565b2798182536ecc06e807874a52ac19a59ba))
* say the tracker host is shown in the trackers list help ([#147](https://github.com/LECOQQ/qbit-ops/issues/147)) ([8968ac8](https://github.com/LECOQQ/qbit-ops/commit/8968ac8b4d6f499f93b63eef1351a4e694f2b2fa))
* say what a listed source candidate keeps of its URL ([#147](https://github.com/LECOQQ/qbit-ops/issues/147)) ([96b11ae](https://github.com/LECOQQ/qbit-ops/commit/96b11ae57ca4fb903fe8ff683f2431407d97caf9))
* say what a status line costs and counts ([#97](https://github.com/LECOQQ/qbit-ops/issues/97)) ([cc943ac](https://github.com/LECOQQ/qbit-ops/commit/cc943acc0d076e8c245575fa1f28aeaf4c30c716))
* say what a yes covers and what is not sent again ([#289](https://github.com/LECOQQ/qbit-ops/issues/289)) ([aa49558](https://github.com/LECOQQ/qbit-ops/commit/aa4955849d81911244769622181019c2012318cc))
* say what CI runs on Windows ([#203](https://github.com/LECOQQ/qbit-ops/issues/203)) ([911415f](https://github.com/LECOQQ/qbit-ops/commit/911415fd75713f1b1564656ad8c45693042cd01f))
* say what torrents add refuses and hides ([#107](https://github.com/LECOQQ/qbit-ops/issues/107)) ([337ceb0](https://github.com/LECOQQ/qbit-ops/commit/337ceb04408bc96a1e1a4c0b03a4ee2a59683246))
* say what tracker views show of an announce URL ([#147](https://github.com/LECOQQ/qbit-ops/issues/147)) ([6314b3c](https://github.com/LECOQQ/qbit-ops/commit/6314b3cb8c9d56e5faf6b1a5b33f2f6030bc154d))
* say when the TUI writes its configuration file ([#147](https://github.com/LECOQQ/qbit-ops/issues/147)) ([5893441](https://github.com/LECOQQ/qbit-ops/commit/5893441223b63ceff842f3ed4bdab6b72ff167fd))
* say when trackers come with the listing ([#136](https://github.com/LECOQQ/qbit-ops/issues/136)) ([05c210f](https://github.com/LECOQQ/qbit-ops/commit/05c210f617b2f3f7d32f13d643da652a9b8bdc70))
* say where to copy a mistyped passkey from ([#115](https://github.com/LECOQQ/qbit-ops/issues/115)) ([1f079bb](https://github.com/LECOQQ/qbit-ops/commit/1f079bb081645008837c03e909e2aed99f5c5fa2))
* say which exit code each new refusal gives ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([367e6e7](https://github.com/LECOQQ/qbit-ops/commit/367e6e7f50718bdcac7f476d18adfe42761aab1d))
* say which parts of an address name an instance ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([f31a4bd](https://github.com/LECOQQ/qbit-ops/commit/f31a4bde52d893c4f36491cce9d372e184365015))
* say which rule names a restore takes as free ([#91](https://github.com/LECOQQ/qbit-ops/issues/91)) ([309bd01](https://github.com/LECOQQ/qbit-ops/commit/309bd01f091d890880a6efabc8a775ed89fba9ec))
* say which shared files the delete does not see ([#115](https://github.com/LECOQQ/qbit-ops/issues/115)) ([1c4ded8](https://github.com/LECOQQ/qbit-ops/commit/1c4ded87104f17c811f8a2f0c2295878db54dfea))
* say which trackers command offers --tracker-health ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([e288702](https://github.com/LECOQQ/qbit-ops/commit/e288702df75d29be8332c8c329eb5eb4ac112237))
* show the command line at work in the recipes ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([e7831d3](https://github.com/LECOQQ/qbit-ops/commit/e7831d30a2baca85d6753c09f8bafe1584e2730a))
* show the passkey recording in both READMEs ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([9c97b14](https://github.com/LECOQQ/qbit-ops/commit/9c97b1436fbed1b78119657ba2a15cf076d4e583))
* show torrents add in both READMEs ([#107](https://github.com/LECOQQ/qbit-ops/issues/107)) ([831f556](https://github.com/LECOQQ/qbit-ops/commit/831f5566896a71bad0f6233bbc8ca7a68af2ad62))
* size the passkey video for its landscape file ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([30740e8](https://github.com/LECOQQ/qbit-ops/commit/30740e803e2981d448629b43f4ca2e867c9d4a48))
* size the terminal videos for their files ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([365518c](https://github.com/LECOQQ/qbit-ops/commit/365518c897380d1f0ced66c49a90694665c1fbf7))
* spare a tagged torrent up to the end of the recipe ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([3f19ffe](https://github.com/LECOQQ/qbit-ops/commit/3f19ffe17e1095b78fa6ddd71a9b3aed9144556b))
* state the cases each failure, cache and form text covers ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([956a2c6](https://github.com/LECOQQ/qbit-ops/commit/956a2c6b62eaf0c5b443ca6a6a7499ce636d4aac))
* state the exceptions of kept files, hosts and passkeys ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([89776de](https://github.com/LECOQQ/qbit-ops/commit/89776de949ad61bbbdde4ee3b6752aba63f70928))
* state the exit code a configuration error now gives ([#237](https://github.com/LECOQQ/qbit-ops/issues/237)) ([e9c2e63](https://github.com/LECOQQ/qbit-ops/commit/e9c2e632e7af3a7ee67434dec5122ba8373727b9))
* state the exit codes the health-style commands give ([#147](https://github.com/LECOQQ/qbit-ops/issues/147)) ([56eefa7](https://github.com/LECOQQ/qbit-ops/commit/56eefa7893ebb20ade427b5f0961952a1fd4d9d2))
* state the limits and previews in the diagrams ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([d3f6797](https://github.com/LECOQQ/qbit-ops/commit/d3f6797d5cb3709574ad534282c1f26b9a3d8e77))
* **status:** say what an unasked full answer means ([#136](https://github.com/LECOQQ/qbit-ops/issues/136)) ([9339daa](https://github.com/LECOQQ/qbit-ops/commit/9339daa3dc4c73064e44173371ec5e80ffea6b0c))
* **status:** say which failures drop the kept library ([#136](https://github.com/LECOQQ/qbit-ops/issues/136)) ([224c002](https://github.com/LECOQQ/qbit-ops/commit/224c00203833f9baad9bb2e384e525c822a69d3d))
* stop the launchers after a refused or failed preview ([#115](https://github.com/LECOQQ/qbit-ops/issues/115)) ([0f4f3c0](https://github.com/LECOQQ/qbit-ops/commit/0f4f3c0df9b7b701a832cd2e5a3f8f658f91db9f))
* tell the README greatest hits as lived situations ([#100](https://github.com/LECOQQ/qbit-ops/issues/100)) ([5ab5973](https://github.com/LECOQQ/qbit-ops/commit/5ab5973a7fa56d3c66577c9741e9839ab4022ad1))
* translate the rule on a file's credentials ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([877468e](https://github.com/LECOQQ/qbit-ops/commit/877468e2c4ef199b396acaefb573d5d36e6cbc0c))
* **tui:** name both keys where comments quote the command bar ([#104](https://github.com/LECOQQ/qbit-ops/issues/104)) ([9ae4eaa](https://github.com/LECOQQ/qbit-ops/commit/9ae4eaa090559ac74d064e0c7ab1bcb09d311063))
* update the recipes to shared files and unregistered ([#115](https://github.com/LECOQQ/qbit-ops/issues/115)) ([975a17c](https://github.com/LECOQQ/qbit-ops/commit/975a17c26f95df202840a11432c6061cfdce176b))
* update the translation marker of the French readme ([#141](https://github.com/LECOQQ/qbit-ops/issues/141)) ([696943e](https://github.com/LECOQQ/qbit-ops/commit/696943eaf1168329aa6101c7c4d8068cc8420644))
* **windows:** say only what holds about file rights ([#203](https://github.com/LECOQQ/qbit-ops/issues/203)) ([b09e379](https://github.com/LECOQQ/qbit-ops/commit/b09e379c639999663c608c5444899ef30e46e4d5))


### Code Refactoring

* keep command line wording out of core messages ([#139](https://github.com/LECOQQ/qbit-ops/issues/139)) ([8a1c59e](https://github.com/LECOQQ/qbit-ops/commit/8a1c59e42c94137ed08f03d1e9b23edc281898df))

## [0.8.0](https://github.com/LECOQQ/qbit-ops/compare/v0.7.2...v0.8.0) (2026-12-18)


### Features

* **backup:** write exports to a 0600 file with --output ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([d9a11af](https://github.com/LECOQQ/qbit-ops/commit/d9a11af81077f4ce0c1c4b94c63d8dbbfbc8d195))
* **client:** prove the API key and name each refusal ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([4564077](https://github.com/LECOQQ/qbit-ops/commit/4564077414a553e150681cce23702f5395f53973))
* **cli:** name the repository after a successful init ([1f6d001](https://github.com/LECOQQ/qbit-ops/commit/1f6d001d6037c8155dbfe524f5979b405e92210f))
* **compat:** add qBittorrent 5.2.4, 5.3.0 and 5.3.1 to the matrix ([#84](https://github.com/LECOQQ/qbit-ops/issues/84)) ([1c25b61](https://github.com/LECOQQ/qbit-ops/commit/1c25b61bcb796d02003840dfcc8eb1d00243c385))
* **config:** authenticate with an API key ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([2985c2a](https://github.com/LECOQQ/qbit-ops/commit/2985c2a1d95861e58c4c30ba891a4c2d17caca0b))
* **doctor:** report the method; send a refused login once ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([a203a23](https://github.com/LECOQQ/qbit-ops/commit/a203a238b677889bd4a07fbc42e1b719bc34ce96))
* **tui:** offer an API key in init and the setup form ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([5fcf534](https://github.com/LECOQQ/qbit-ops/commit/5fcf53445fb87db2eef4a87fdbe9352896f897fe))


### Bug Fixes

* **auth:** name the variables the connection employs ([#64](https://github.com/LECOQQ/qbit-ops/issues/64)) ([985560e](https://github.com/LECOQQ/qbit-ops/commit/985560e53024f08682b6c5a43e21526d032315e0))
* **backup:** refuse an export whose tags are not a string list ([#138](https://github.com/LECOQQ/qbit-ops/issues/138)) ([55aa2a3](https://github.com/LECOQQ/qbit-ops/commit/55aa2a32e078e2f603bb29c5a3936a255ab0c933))
* **bencode:** refuse integers the specification does not define ([#138](https://github.com/LECOQQ/qbit-ops/issues/138)) ([64991bc](https://github.com/LECOQQ/qbit-ops/commit/64991bc693130a35beb31386b0a8a72d01c52424))
* **ci:** count only the bot's review issue and serialize the job ([#85](https://github.com/LECOQQ/qbit-ops/issues/85)) ([c7935fc](https://github.com/LECOQQ/qbit-ops/commit/c7935fc5e7d12bf0334f13e934c0b7a2862299b8))
* **ci:** open an issue when the matrix review is overdue ([#85](https://github.com/LECOQQ/qbit-ops/issues/85)) ([c40f4fb](https://github.com/LECOQQ/qbit-ops/commit/c40f4fbb3df7e67e075dc3315704a6469c819a66))
* **ci:** refuse to open the review issue on a full search ([#85](https://github.com/LECOQQ/qbit-ops/issues/85)) ([fcef366](https://github.com/LECOQQ/qbit-ops/commit/fcef366a70b557b975bbe9700c3815bbf1141773))
* **cli:** cache empty live completion results ([378efd6](https://github.com/LECOQQ/qbit-ops/commit/378efd6a71185835efc2b2a6e8b125dc5ffcd1e3))
* **client:** blank a refused login, mask before reading ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([2859d19](https://github.com/LECOQQ/qbit-ops/commit/2859d199e53d71cd624135fec628004ba6a94555))
* **client:** judge a redirect by the request requests prepares ([#128](https://github.com/LECOQQ/qbit-ops/issues/128)) ([4ba1c34](https://github.com/LECOQQ/qbit-ops/commit/4ba1c34501ecd5b2cb4ee3695cfa1b3f7db3ba88))
* **client:** keep retrying a redirect whose body read fails ([#128](https://github.com/LECOQQ/qbit-ops/issues/128)) ([851843f](https://github.com/LECOQQ/qbit-ops/commit/851843f6062b789ea2fd61d9e310f512b0795f5b))
* **client:** mask the key in responses, read the version whole ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([8b482ff](https://github.com/LECOQQ/qbit-ops/commit/8b482ff26c5ab3e5734d0b3b931e66d12be5bbc4))
* **client:** name a banned address on a refused login ([#102](https://github.com/LECOQQ/qbit-ops/issues/102)) ([71a4162](https://github.com/LECOQQ/qbit-ops/commit/71a41621fc4bdc6575b98f1192d358255daed5bc))
* **client:** refuse a redirect from https to http ([#128](https://github.com/LECOQQ/qbit-ops/issues/128)) ([b64be52](https://github.com/LECOQQ/qbit-ops/commit/b64be52450a00133a7ab990f6d20f5720de97c1a)), refs [#134](https://github.com/LECOQQ/qbit-ops/issues/134)
* **client:** refuse an unreadable https redirect, pin the guard ([#128](https://github.com/LECOQQ/qbit-ops/issues/128)) ([81cf7b2](https://github.com/LECOQQ/qbit-ops/commit/81cf7b23b525ecdcddecf43da75571e55fe8cc74))
* **client:** refuse every redirect target requests cannot read ([#128](https://github.com/LECOQQ/qbit-ops/issues/128)) ([4bd807b](https://github.com/LECOQQ/qbit-ops/commit/4bd807b14256c60272cff2e6d3f204377790d6ca))
* **cli:** keep piped errors on one line instead of wrapping at 80 columns ([93ce4e1](https://github.com/LECOQQ/qbit-ops/commit/93ce4e1e289c10fd5f0bce798142955ce9490dca))
* **cli:** keep third-party text out of Rich markup ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([85ca3c7](https://github.com/LECOQQ/qbit-ops/commit/85ca3c7d10de3e85c1e8cfa0496d0313b774b402))
* **cli:** make control characters from third-party text visible ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([d2a13e1](https://github.com/LECOQQ/qbit-ops/commit/d2a13e1707055bb1487f38e9e8175497cff59644))
* **cli:** make third-party text strict and escape it before Rich ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([5d67284](https://github.com/LECOQQ/qbit-ops/commit/5d672841f744459a66aef486d9c300497979b40e))
* **compat:** date the speed-limit endpoints from Web API 2.16.0 ([#84](https://github.com/LECOQQ/qbit-ops/issues/84)) ([c9b6a31](https://github.com/LECOQQ/qbit-ops/commit/c9b6a3176dd4751ead3d14d65022384940edffe4))
* **completion:** keep the cache in the user cache directory ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([74117ec](https://github.com/LECOQQ/qbit-ops/commit/74117ec32ba2797254a8b85a794ea7b439b386bd))
* **config:** advise the key only when none is set ([#64](https://github.com/LECOQQ/qbit-ops/issues/64)) ([b9f86dc](https://github.com/LECOQQ/qbit-ops/commit/b9f86dcc60f7d93f66a0bf57d41b34fb9acbbe70))
* **config:** an unsendable key is a configuration error ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([f13e552](https://github.com/LECOQQ/qbit-ops/commit/f13e5528d687c55035e38c621fa6f0a9c9401ce4))
* **config:** ignore the project .env host when the shell sets one ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([e76be6b](https://github.com/LECOQQ/qbit-ops/commit/e76be6ba516ba3059b65df7c990647dc9e17d201))
* **config:** load only qbit-ops variables from a project .env ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([4bd0b03](https://github.com/LECOQQ/qbit-ops/commit/4bd0b0351cf0fe1565ff4accd5f17ed5410404af))
* **config:** name a project .env only when it is read ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([a587476](https://github.com/LECOQQ/qbit-ops/commit/a587476b716ddf1056a571c6368a79e26cb17eaa))
* **config:** never write the four project settings to the env ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([3661f12](https://github.com/LECOQQ/qbit-ops/commit/3661f12235286d0601e98c33f322a77c1649d905))
* **config:** read named instances like the single connection ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([2affe07](https://github.com/LECOQQ/qbit-ops/commit/2affe07d9630b31911d7dd2d81652dbc09e67b3d))
* **config:** read PYTHON_DOTENV_DISABLED from no file ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([ac8a624](https://github.com/LECOQQ/qbit-ops/commit/ac8a624a64e7d3f8459c07c5522c5a261dfea201))
* **config:** read the project .env one way, count empty variables ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([0548b66](https://github.com/LECOQQ/qbit-ops/commit/0548b66a807dddfeec532e054a51ea6f3f6b2d20))
* **config:** report an unreadable env file as a config error ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([d5899ae](https://github.com/LECOQQ/qbit-ops/commit/d5899ae77fe8dd6bc195a97cd3f4644203248d2a))
* **config:** resolve the configuration in one place ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([e01cef1](https://github.com/LECOQQ/qbit-ops/commit/e01cef12983370c8d26d0142810cf311fbdd7b49))
* **core:** put torrents_add behind a port and guard calls ([#138](https://github.com/LECOQQ/qbit-ops/issues/138)) ([dddef15](https://github.com/LECOQQ/qbit-ops/commit/dddef15505e75cf420b5981303d98f467f23493b))
* **delete:** show what a delete removes ([#138](https://github.com/LECOQQ/qbit-ops/issues/138)) ([c321b34](https://github.com/LECOQQ/qbit-ops/commit/c321b341d04490b3b83547d4d1f3bae485402e3b))
* **doctor:** name the password variables from their constants ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([6629b9c](https://github.com/LECOQQ/qbit-ops/commit/6629b9c0a941c9096a963ddd6968955c6b4cd499))
* **doctor:** report an unreadable config file; keep a save sound ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([a3f4f34](https://github.com/LECOQQ/qbit-ops/commit/a3f4f344e92ef0086a74e06e6560b0983b2f033e))
* **doctor:** word a key's checks for a key, not a login ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([66412a4](https://github.com/LECOQQ/qbit-ops/commit/66412a4dcd114417c645fb4f30bb251899d74319))
* **doctor:** wrap the remediation line for the linter ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([e1b8375](https://github.com/LECOQQ/qbit-ops/commit/e1b8375e86de4679f5a63a5cfd202de7639362da))
* **import:** keep the reason of an HTTP refusal ([#138](https://github.com/LECOQQ/qbit-ops/issues/138)) ([11ee04e](https://github.com/LECOQQ/qbit-ops/commit/11ee04e2cc44701aa3d52cd29aef84961505b294))
* **import:** make server text safe and short before it is shown ([#138](https://github.com/LECOQQ/qbit-ops/issues/138)) ([e3ee621](https://github.com/LECOQQ/qbit-ops/commit/e3ee621090f76b085034a02252450af1b1563f4b))
* **import:** report torrents qBittorrent refused ([#138](https://github.com/LECOQQ/qbit-ops/issues/138)) ([70d19cc](https://github.com/LECOQQ/qbit-ops/commit/70d19cc009ffc5dac4ef65f4433188ffbd37c3cd))
* **import:** say INCOMPLETE, not APPLIED, on a refused import ([#138](https://github.com/LECOQQ/qbit-ops/issues/138)) ([9d37d90](https://github.com/LECOQQ/qbit-ops/commit/9d37d90eeb575f5f3f6ed2cff3e2b84b0c4f2022))
* recognize forced metadata downloads ([1ec1a74](https://github.com/LECOQQ/qbit-ops/commit/1ec1a742c4e456bd439af9486b97d33d19f3a231))
* **sast:** leave nosemgrep-suppressed findings out of the SARIF ([c52ff9a](https://github.com/LECOQQ/qbit-ops/commit/c52ff9a3b385040451415ea8491762af600098b9))
* **setup:** refuse a looping symlink on every Python version ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([5c7fa35](https://github.com/LECOQQ/qbit-ops/commit/5c7fa35650e94382450556e807a018318f2d4c8f))
* **setup:** report a looping symlink as an OS error ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([ba3a4a6](https://github.com/LECOQQ/qbit-ops/commit/ba3a4a6cbcea807e3c35793e5dc41bb6bd7252f6))
* **setup:** write the config file through a private temp file ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([21cad7c](https://github.com/LECOQQ/qbit-ops/commit/21cad7cdc2bb906f19b18c6ea788f449bda5b932))
* **status:** keep a refused watch's traceback bounded ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([dea0787](https://github.com/LECOQQ/qbit-ops/commit/dea0787f7e6050d906b110d8950edcb696265082))
* **trackers:** sanitize long text in linear time ([#138](https://github.com/LECOQQ/qbit-ops/issues/138)) ([0534269](https://github.com/LECOQQ/qbit-ops/commit/0534269af5eff7e9e6c50c69b150f972c6fb7e9d))
* **tui:** keep the login form usable after a refused login ([#103](https://github.com/LECOQQ/qbit-ops/issues/103)) ([77a201f](https://github.com/LECOQQ/qbit-ops/commit/77a201fbc255cfd98770f9842d7164007f6c9120))
* **tui:** name a refused login and open the form once ([#103](https://github.com/LECOQQ/qbit-ops/issues/103)) ([6e69368](https://github.com/LECOQQ/qbit-ops/commit/6e693687928f847bf0574ac7e88c9d406f17735f))
* **tui:** only claim a hash copy the clipboard confirmed ([c3ef8ac](https://github.com/LECOQQ/qbit-ops/commit/c3ef8ac680732dfc0d24933f91bc5712b818af7d)), refs [#106](https://github.com/LECOQQ/qbit-ops/issues/106)
* **tui:** refuse a delete plan on apply before any call ([#138](https://github.com/LECOQQ/qbit-ops/issues/138)) ([8487e25](https://github.com/LECOQQ/qbit-ops/commit/8487e25d0ebb896b59ca449ec0ff676eef4ae0b5))
* **tui:** show control characters of server text ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([8fbb8d4](https://github.com/LECOQQ/qbit-ops/commit/8fbb8d44893d0d893ab02d82aa82336e980ef544))
* **tui:** show every server text as written, never as markup ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([712c1ad](https://github.com/LECOQQ/qbit-ops/commit/712c1add519fcfcf67f0023200b844c403af3489))
* **tui:** skip the search debounce when the app stops running ([#103](https://github.com/LECOQQ/qbit-ops/issues/103)) ([fb51131](https://github.com/LECOQQ/qbit-ops/commit/fb51131509a559d3d563edf4456ba34c44d13de9))
* **tui:** stop logging in after a refused login ([#103](https://github.com/LECOQQ/qbit-ops/issues/103)) ([97a71ae](https://github.com/LECOQQ/qbit-ops/commit/97a71aefd66c14124bfb345fea4bfcbce5b5417c))


### Documentation

* add a French README with a language switch ([09c85c4](https://github.com/LECOQQ/qbit-ops/commit/09c85c45a0b0f66b0f92a211ac0fe34310c02a82))
* add the docs index, contribution rules and tag-based publishing ([ec5e016](https://github.com/LECOQQ/qbit-ops/commit/ec5e016b1be468c8b5deb6836f9beaf1532a4717))
* bring stale pages back in line with the code ([#142](https://github.com/LECOQQ/qbit-ops/issues/142)) ([0dbc6bf](https://github.com/LECOQQ/qbit-ops/commit/0dbc6bf84da76deb56bfedef862b34917bb5be55))
* **compat:** record the speed-limit endpoints of Web API 2.16 ([#84](https://github.com/LECOQQ/qbit-ops/issues/84)) ([ce34eae](https://github.com/LECOQQ/qbit-ops/commit/ce34eaea1978099d1bb1a7d01d8ed23db212443e))
* **contributing:** look for people, not pull request pipelines ([6d02b08](https://github.com/LECOQQ/qbit-ops/commit/6d02b086059c69f801e9f1e9886e32ae665badf5))
* **contributing:** start first contributions with a small issue ([38d668e](https://github.com/LECOQQ/qbit-ops/commit/38d668e55f613722562235d46f9a035c0374225a))
* **contributing:** wait for the assignment before a pull request ([ccec199](https://github.com/LECOQQ/qbit-ops/commit/ccec1997c7290047b0438ddf8fcfbdde7b69b8b7))
* correct the exit codes of backup diff ([#142](https://github.com/LECOQQ/qbit-ops/issues/142)) ([3201df9](https://github.com/LECOQQ/qbit-ops/commit/3201df9cf4599df496e9d939668f9c47d3ba2477))
* describe the issue format and welcome agent pull requests ([4d35dff](https://github.com/LECOQQ/qbit-ops/commit/4d35dffa3d223ffe136586c31d74b095f61c6b7e))
* document the API key and the refused-login counts ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([27d5f1d](https://github.com/LECOQQ/qbit-ops/commit/27d5f1d1a290d7b832de836b610407202f009568))
* drop "as before" wording from help and a docstring ([#142](https://github.com/LECOQQ/qbit-ops/issues/142)) ([b28f5e8](https://github.com/LECOQQ/qbit-ops/commit/b28f5e80180a6b4a11f9c411617784f6e06bbd00))
* **import:** describe INCOMPLETE and the kept reasons exactly ([#138](https://github.com/LECOQQ/qbit-ops/issues/138)) ([c0977ed](https://github.com/LECOQQ/qbit-ops/commit/c0977ed3d244f62a78a3a9387b087ceb68653d93))
* **issues:** define good first issue by the approach in the issue ([79380d4](https://github.com/LECOQQ/qbit-ops/commit/79380d43abf5a282e5039b279e1be87076bd4a45))
* point the scan sections to security.yml ([1497285](https://github.com/LECOQQ/qbit-ops/commit/14972856d3a1e3f1f167254927844ba54efa292a))
* **readme:** mark the French README as up to date ([173d274](https://github.com/LECOQQ/qbit-ops/commit/173d2748ccb10dfee1d7e24d2a25c9d8e0e1b803))
* **readme:** refresh the translation marker ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([0078b5c](https://github.com/LECOQQ/qbit-ops/commit/0078b5ccf6e8b8d72fa42c3d65162b034eee773f))
* **readme:** show the total PyPI downloads ([2417ee3](https://github.com/LECOQQ/qbit-ops/commit/2417ee34a44028a6b6b831ac551be7a96a4a63c6))
* **readme:** translate the empty project .env note ([#134](https://github.com/LECOQQ/qbit-ops/issues/134)) ([925fa82](https://github.com/LECOQQ/qbit-ops/commit/925fa82d608a9ca8ed1b6a3ba397c15c5d45cb96))
* retry a failed publication by re-running its failed jobs ([5f8a926](https://github.com/LECOQQ/qbit-ops/commit/5f8a9266f8b903da20b0c020a131d1e8baafe130))
* rewrap the `list` --help paragraph ([#142](https://github.com/LECOQQ/qbit-ops/issues/142)) ([782287e](https://github.com/LECOQQ/qbit-ops/commit/782287e933e2f0bf789cbdf1e50570409d9aee87))
* say what a refused key and a refused watch cost ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([f52dbce](https://github.com/LECOQQ/qbit-ops/commit/f52dbce6bf4ad5ba56a8d5ba6566d64f1e647a6e))
* say what holds for the key and the password ([#175](https://github.com/LECOQQ/qbit-ops/issues/175)) ([22500b6](https://github.com/LECOQQ/qbit-ops/commit/22500b61904c934420c353f352d75f75155c767d))
* **test:** drop a pointer to a file the repository does not ship ([#84](https://github.com/LECOQQ/qbit-ops/issues/84)) ([a35b09c](https://github.com/LECOQQ/qbit-ops/commit/a35b09c0db3084f8b58eacbc30129da2fb4ce216))
* tighten four lines after review ([#142](https://github.com/LECOQQ/qbit-ops/issues/142)) ([4cf55c7](https://github.com/LECOQQ/qbit-ops/commit/4cf55c7928898eebb6472c46217a62f6533c03d4))

## [0.7.2](https://github.com/LECOQQ/qbit-ops/compare/v0.7.1...v0.7.2) (2026-12-07)


### Bug Fixes

* **deps:** update dependency qbittorrent-api to v2026.11.0 ([5444b89](https://github.com/LECOQQ/qbit-ops/commit/5444b8972e3f95bcadc6d92d2117a41a3148aecf))
* **deps:** update dependency typer to v0.29.3 ([5051202](https://github.com/LECOQQ/qbit-ops/commit/5051202c13cab6f80159a460457e345d1e0b2392))
* **deps:** update python dependencies (non-major) to v26.4 ([50d3ab3](https://github.com/LECOQQ/qbit-ops/commit/50d3ab323869e8be31e2f76175ee94832bb3f3a7))
* **qbit-core:** keep credentials out of the connection error ([414adf8](https://github.com/LECOQQ/qbit-ops/commit/414adf8d2fba99bf24626afb3aa05afb8c496931))
* **qbit-core:** never fall back to plain HTTP for an https host ([d370628](https://github.com/LECOQQ/qbit-ops/commit/d37062828423204c0f154013ad7b0d1a8ca64642))
* **sast:** fetch the opengrep v2 binary under its new name ([c031006](https://github.com/LECOQQ/qbit-ops/commit/c031006577f84a69fbb013853f9a6b8f9ba31226))


### Documentation

* **readme:** lead with what qbit-ops does, move install details to docs/INSTALL.md ([0b5a1ff](https://github.com/LECOQQ/qbit-ops/commit/0b5a1ff5048b5013d981cdee2be27d24dcae34c0))
* **readme:** point the tap badge at its CI workflow ([6096abb](https://github.com/LECOQQ/qbit-ops/commit/6096abb41c1c5af0b3ee8129bfab2c71e21dd875))

## [0.7.1](https://github.com/LECOQQ/qbit-ops/compare/v0.7.0...v0.7.1) (2026-10-30)


### Bug Fixes

* **csv:** neutralise spreadsheet formulas in CSV output ([1f20774](https://github.com/LECOQQ/qbit-ops/commit/1f20774a559ab45624ece32e3c009b22b5391195))
* **sast:** clean temporary files without a RETURN trap ([a887b10](https://github.com/LECOQQ/qbit-ops/commit/a887b1070d44d6ec41967befdd8466062b15b4cc))
* **sast:** run the engine test without the project conftest ([6322baa](https://github.com/LECOQQ/qbit-ops/commit/6322baa81984ff020fa5aad52b398a2ee5ce7669))
* **worktree-clean:** accept a branch integrated by rebase ([d99d064](https://github.com/LECOQQ/qbit-ops/commit/d99d0642bbbc82758691e5a04d8bbb145b468f55))


### Documentation

* add a pull request template and issue forms ([0422737](https://github.com/LECOQQ/qbit-ops/commit/0422737a004cc9bf599cdc66a22fa86aa0a64b65))
* **assets:** draw the logo as a cartoon mascot ([3acff47](https://github.com/LECOQQ/qbit-ops/commit/3acff47bdec3658e93590777f35a157dae9235c8))
* **security:** add a security policy ([b2c0d22](https://github.com/LECOQQ/qbit-ops/commit/b2c0d225c218857a0a77c1b239098cd86afb5897))

## [0.7.0](https://github.com/LECOQQ/qbit-ops/compare/v0.6.0...v0.7.0) (2026-10-27)


### Features

* **core:** transfer controls, named instances and a request timeout for library consumers ([#31](https://github.com/LECOQQ/qbit-ops/issues/31)) ([293ac59](https://github.com/LECOQQ/qbit-ops/commit/293ac59e1c6c3e030c5ecabf256d3a1a47a0910d))


### Bug Fixes

* **deps:** update python dependencies (non-major) to v1.2.4 ([058f817](https://github.com/LECOQQ/qbit-ops/commit/058f817321d16ac320311ffde8536a407cbbee23))

## [0.6.0](https://github.com/LECOQQ/qbit-ops/compare/v0.5.0...v0.6.0) (2026-09-04)


### ⚠ BREAKING CHANGES

* **sorting:** `trackers list` now orders by torrent count descending instead of by hostname. A script reading its first row gets a different tracker; pass `--sort tracker` to restore the previous order.

### Features

* **cli:** complete --category, --tag and --tracker from a local cache ([125e485](https://github.com/LECOQQ/qbit-ops/commit/125e4852a6b4f4a67cff19bd3ec82f15e75f601a))
* **cli:** complete the closed-enum values shell completion never offered ([425fd4e](https://github.com/LECOQQ/qbit-ops/commit/425fd4e3545b7ceac014c28238837a07779eef23))
* **demo:** render the card GitHub shows when the repo is shared ([8df4f9d](https://github.com/LECOQQ/qbit-ops/commit/8df4f9de01bc9fb831033463de408a96410fef97))
* **install:** add a curl | sh installer wrapping uv ([871e41b](https://github.com/LECOQQ/qbit-ops/commit/871e41b1dd27e57d026fb50ea4c7701e5b4f625c))
* **qa:** catch a passkey that no keyword announces ([3b59732](https://github.com/LECOQQ/qbit-ops/commit/3b597324606c8b0b861e1d2bd4b68131c1cc0b0b))
* **sorting:** add --sort and --desc to torrents list and trackers list ([49f9b08](https://github.com/LECOQQ/qbit-ops/commit/49f9b08dfc9abfad46b2f6890627209b0a33dcf5))
* **tooling:** refuse the two provenance markers that travel with the trailer ([b231c0e](https://github.com/LECOQQ/qbit-ops/commit/b231c0e0d84310a0c23d60850d0b3cf5d6f2c9bb))
* **tui:** let an already-running TUI reconfigure its connection ([fa21271](https://github.com/LECOQQ/qbit-ops/commit/fa2127182bc6c2bef1dee809af6d4d617ba4b348))
* **tui:** sample the graph continuously instead of pausing off Overview ([c4126d4](https://github.com/LECOQQ/qbit-ops/commit/c4126d414570ed01287eb5600ecd029e477cd81c))


### Bug Fixes

* **demo:** render the social card at the ratio that unfurls uncropped ([574972f](https://github.com/LECOQQ/qbit-ops/commit/574972f9c4a0352186acabe62e521f69da68deb9))
* **gallery:** name a tracker that cannot be reached ([2cc546f](https://github.com/LECOQQ/qbit-ops/commit/2cc546f4b70b17f469b8daec852738c055d1a83c))
* **tests:** assert the rate window was replaced, not that it is empty ([3f6e573](https://github.com/LECOQQ/qbit-ops/commit/3f6e573b64174c62b6d525f789e7535f446789b5))
* **tui:** announce the setup form's way out where it has one ([41442d0](https://github.com/LECOQQ/qbit-ops/commit/41442d0272246d7483e57d5cfc462b12a4763932))
* **tui:** capitalise the Overview tracker headings ([d8a755f](https://github.com/LECOQQ/qbit-ops/commit/d8a755f41252bdbaebcdea9b71e575a23f27ebfe))
* **tui:** stop modal up/down from landing on the dialog container ([dcaa879](https://github.com/LECOQQ/qbit-ops/commit/dcaa879319beafab368cd97804e9bb60dddc2d96))


### Performance Improvements

* **refresh:** stop paying twice for the library on every refresh ([017f63d](https://github.com/LECOQQ/qbit-ops/commit/017f63d4368051f3733a9880ca3a3daded447cdb))


### Documentation

* **readme:** cut what explains the build rather than the product ([e368299](https://github.com/LECOQQ/qbit-ops/commit/e3682996e0b5de11efcb4f6a505e7787c6492c0f))
* **readme:** let release-please carry the install URL's version ([0e0a8cb](https://github.com/LECOQQ/qbit-ops/commit/0e0a8cb855bdb2f260f347cdb769b6a36f0632d0))
* **readme:** say that completion exists, and that it survives an upgrade ([47d5a44](https://github.com/LECOQQ/qbit-ops/commit/47d5a44246430331c2a97568a048a996673c02d5))
* **readme:** show the prompt before the pipe, and where the config lands ([34f804d](https://github.com/LECOQQ/qbit-ops/commit/34f804dd914131a97468798179c7683575c09953))
* **roadmap:** move the shipped milestone where shipped milestones go ([dd49cfc](https://github.com/LECOQQ/qbit-ops/commit/dd49cfcb19061df601b327b02e9f5904f9c30b94))
* **roadmap:** name v0.6.0 for what it ships, not for what was planned ([7bed2f0](https://github.com/LECOQQ/qbit-ops/commit/7bed2f0cbc56f429a49a3fc01722f0f01acba964))
* say what the package is on the one line PyPI shows ([075ab16](https://github.com/LECOQQ/qbit-ops/commit/075ab164dd8063988d052dd4867fed8764f70bb0))

## [0.5.0](https://github.com/LECOQQ/qbit-ops/compare/v0.4.0...v0.5.0) (2026-08-24)


### ⚠ BREAKING CHANGES

* **trackers:** `trackers remove --match` is removed. Tracker identification no longer consults it, and `remove` has no target to compare against, so the option governed nothing. `--source` and `--tracker` now take a host, or a `{passkey}` template, instead of a full announce URL.
* **search:** `torrents inspect --name` and `--limit` are removed with no alias -- `torrents search` replaces them. In search output, `match_score` becomes `match`, the tier name; `summary.matched` now counts before truncation, alongside `returned` and `truncated`, so it answers "how many are there" rather than "how many did you print".

### Features

* **config:** guide a fresh install to its first working command ([7477896](https://github.com/LECOQQ/qbit-ops/commit/747789602b10f0c7e88ebc19c30ba113b8925242))
* **demo:** give every fixture a tracker, live and dead ([b6df70a](https://github.com/LECOQQ/qbit-ops/commit/b6df70aeb81fa4774d18466d6c2340a82a348729))
* **demo:** give the Overview graph a real, reproducible transfer ([d135722](https://github.com/LECOQQ/qbit-ops/commit/d1357225b8857579331daa0e20e884c8d8d08e33))
* **docker:** publish multi-arch container images to GHCR ([9c129e0](https://github.com/LECOQQ/qbit-ops/commit/9c129e0d9f0bcac4f75236e0e626bb6ebd13908d))
* **mcp:** add an aggregate tool over a filtered selection ([a5176dc](https://github.com/LECOQQ/qbit-ops/commit/a5176dc11c40fbabc12c8185f797a21b36b2a331))
* **mcp:** add an experimental read-only MCP surface ([f5e561b](https://github.com/LECOQQ/qbit-ops/commit/f5e561b8f6798263890d4c469121ae4912611f12))
* **search:** add `torrents search` and make the TUI `/` tolerant ([f5ef07f](https://github.com/LECOQQ/qbit-ops/commit/f5ef07fe89948b42d9bbd95dad284385f7d1d28e))
* **search:** add the ranking engine behind `torrents search` ([5b1fc28](https://github.com/LECOQQ/qbit-ops/commit/5b1fc283d66c31dc3645b4be989d17a09ff6c42f))
* **stats:** read a cumulative seed time in conventional units ([b32936b](https://github.com/LECOQQ/qbit-ops/commit/b32936bdcfeabb44f86f099e72e4fdda042ed8cb))
* **status,explain:** stop flagging a stall completed from local data ([98fce0a](https://github.com/LECOQQ/qbit-ops/commit/98fce0af11018216e5cd95d1fb8f04eb21ab935f))
* **tooling:** check references inside code prose, not only Markdown ([e7bc498](https://github.com/LECOQQ/qbit-ops/commit/e7bc498d57f488fb98c03a95dd7f666272fefbdc))
* **tooling:** enforce commit provenance and prove squash integration ([33f54ef](https://github.com/LECOQQ/qbit-ops/commit/33f54ef4a092094318713b49530bb89eee16d544))
* **tooling:** gate AI hygiene and break the diff down by kind of work ([7fa358f](https://github.com/LECOQQ/qbit-ops/commit/7fa358feb8e3396680a3e80a7267c8297e881ec6))
* **tooling:** give each feature worktree its own proven virtualenv ([7208082](https://github.com/LECOQQ/qbit-ops/commit/7208082447c800b0afa9603a6ed67db1f2ebf0be))
* **tooling:** isolate the test suite from the operator's own instance ([4d84361](https://github.com/LECOQQ/qbit-ops/commit/4d843611d267561e7c957a311e5acbd67b5b09ea))
* **tooling:** refuse a commit body written as prose ([f988518](https://github.com/LECOQQ/qbit-ops/commit/f9885180ac27ccd5b701b64023f8d111f4168f61))
* **torrents:** add `torrents stats` over a canonical measure model ([0b7e800](https://github.com/LECOQQ/qbit-ops/commit/0b7e800e53d58362c95d1119ef69748b91d6fff6))
* **torrents:** add `torrents throttle` for bulk rate limiting ([854d3bf](https://github.com/LECOQQ/qbit-ops/commit/854d3bf80a3a16be29747799c7239dd7b0be4f8a))
* **torrents:** bound `torrents list` output with --limit ([47e6240](https://github.com/LECOQQ/qbit-ops/commit/47e6240a15035e4bcbfa55432d9014a5ab868706))
* **torrents:** carry per-torrent rate limits on the central model ([7d8b4b5](https://github.com/LECOQQ/qbit-ops/commit/7d8b4b5c678955c847f81d022aa2898d107fa6c8))
* **torrents:** give bulk actions a machine-readable result ([18662eb](https://github.com/LECOQQ/qbit-ops/commit/18662eba23bf891bda2989964bc44ded71bf640d))
* **torrents:** manage categories and tags in bulk ([c5850a6](https://github.com/LECOQQ/qbit-ops/commit/c5850a6bf0f210de771c831152896aafb079bd8e))
* **trackers:** make `trackers list` readable on a normal terminal ([9c8b652](https://github.com/LECOQQ/qbit-ops/commit/9c8b652f137d8ec71fba1dd581158d46ddac1007))
* **trackers:** name a tracker without naming its passkey ([185b136](https://github.com/LECOQQ/qbit-ops/commit/185b13690b68e8a702e035616bb82b8b3dae8169))
* **trackers:** report per-tracker volume and filter by tracker health ([74a28c0](https://github.com/LECOQQ/qbit-ops/commit/74a28c0d40fbc85fbc13d17aaaa8d06be2122496))
* **tui:** announce a section key the window manager cannot take away ([9c9dd85](https://github.com/LECOQQ/qbit-ops/commit/9c9dd85748791d0ab4321b75f4d66a195e82ac9c))
* **tui:** announce the select-visible key in the command bar ([dc6154c](https://github.com/LECOQQ/qbit-ops/commit/dc6154cc3d6624facbccb7173d54fe3c8989c3e6))
* **tui:** give every surface one frame, one sheet, one palette ([9a24987](https://github.com/LECOQQ/qbit-ops/commit/9a24987dd3b41d61cbca7c20f6b79613d329f70a))
* **tui:** give the four value actions a modal that collects the argument ([8169f2c](https://github.com/LECOQQ/qbit-ops/commit/8169f2c99d65ac5de3bfaca55eddaa95f70fd4d9))
* **tui:** put all 27 filter fields behind four tabs you commit on Apply ([c46f38b](https://github.com/LECOQQ/qbit-ops/commit/c46f38b2c45d11c0f481b78060bc6ad117d5d6b2))
* **tui:** trace the transfer second by second, in a page that holds still ([4f7c9a9](https://github.com/LECOQQ/qbit-ops/commit/4f7c9a9ea5d52dcafbc38d670c8663c3b9c307c8))
* **tui:** turn the Overview into a live picture of the transfer ([016842f](https://github.com/LECOQQ/qbit-ops/commit/016842fb8e3a31369f54ec82bc97919b2dbd50fd))


### Bug Fixes

* **cli,mcp:** let a caller read the tags it just filtered on ([ab41ffe](https://github.com/LECOQQ/qbit-ops/commit/ab41ffe7f647f127343edb3c80e4627f58596491))
* **cli:** name the summary row for what it holds ([f633a9e](https://github.com/LECOQQ/qbit-ops/commit/f633a9eb403508b61666f1220ae53375cd566170))
* **cli:** stop advertising --tracker as repeatable on report commands ([f5d8165](https://github.com/LECOQQ/qbit-ops/commit/f5d8165c9a8122b1fe3a338591f4034f3a3d1e0e))
* **cli:** stop printing a summary that repeats the only finding ([d60a923](https://github.com/LECOQQ/qbit-ops/commit/d60a92376d3ec4adb58cbd0c25a6bacb92694eef))
* **config,trackers:** stop a secret reaching a place it was never meant to ([b205b01](https://github.com/LECOQQ/qbit-ops/commit/b205b01f5b36a14ac0f38974a49f8e766696aa01))
* **core,cli,tui:** hold the contract when a third party controls the input ([c2c49f8](https://github.com/LECOQQ/qbit-ops/commit/c2c49f813ce20fc9a03c8b4d44ada9b828fa1091))
* **demo:** let the stills show a library, not a single row ([6cbdce0](https://github.com/LECOQQ/qbit-ops/commit/6cbdce08e0c245962e9277bed651195bb851c2ef))
* **demo:** record a run that shows what it claims to show ([b1e4341](https://github.com/LECOQQ/qbit-ops/commit/b1e43411fb128882aef70b5dc6181a4d641bedbd))
* **demo:** stop pointing the docs gate at a directory that is not there ([08ca988](https://github.com/LECOQQ/qbit-ops/commit/08ca988c3ba6ca73ea07c9f2122bd1fb22d088d0))
* **gates:** let five checks fail on what they were written to catch ([dc61e61](https://github.com/LECOQQ/qbit-ops/commit/dc61e6178ec100dc8ef93049b36f909394d96336))
* **mcp:** answer from the same engine the CLI answers from ([c2afbb2](https://github.com/LECOQQ/qbit-ops/commit/c2afbb217f4a5b2971db277703060a196027ea0e))
* **mcp:** make the cap a page size and stop refetching the library ([d86192e](https://github.com/LECOQQ/qbit-ops/commit/d86192ed8e3f1e3df27e81acc3113a24b9a41469))
* **mcp:** stop dropping evidence, limitations and category ([526d61a](https://github.com/LECOQQ/qbit-ops/commit/526d61ac604c31a227b1ad6c908ea2aeaa19a15a))
* **qa:** make `make secrets` work on every gitleaks 8.x ([61d2a4d](https://github.com/LECOQQ/qbit-ops/commit/61d2a4d235c8268d4f4cb5fb64a7282933cf35a2))
* **release:** re-anchor release-please after the history rewrite ([f02d308](https://github.com/LECOQQ/qbit-ops/commit/f02d308c7e66c2f775cb5f7ae874980fd9a17dc4))
* **secrets:** stop scanning the one file that logs arbitrary commands ([747ab1d](https://github.com/LECOQQ/qbit-ops/commit/747ab1d028129c5a5c83ff8acdb0de850ea6cf0d))
* **tooling:** detect a worktree leak and provision the venv ([f1b57dd](https://github.com/LECOQQ/qbit-ops/commit/f1b57dda18c2ab34aa2c6222839e0146cca0ef7d))
* **torrents:** report the status a bulk mutation actually reached ([d5b6bfe](https://github.com/LECOQQ/qbit-ops/commit/d5b6bfe54b27b9d8ceb2b02d00456e9d6d01206d))
* **tui,docs:** derive the numbers that were transcribed by hand ([04ef44c](https://github.com/LECOQQ/qbit-ops/commit/04ef44cd56889b48b2530111c97ba14f72cb5e90))
* **tui:** leave a value modal by the key everyone already presses ([ba81990](https://github.com/LECOQQ/qbit-ops/commit/ba81990e06a1da7812605576379773289b88b570))
* **tui:** make delete inexpressible, not merely unimported ([fcbc680](https://github.com/LECOQQ/qbit-ops/commit/fcbc680f7d04c870b94e91e34803d51df0c26ea7))
* **tui:** measure the layout that is there, not the one a filter left ([f707391](https://github.com/LECOQQ/qbit-ops/commit/f70739168328cd3d82a7c941c5436a8bfcd50d3f))
* **tui:** repair the missing-extra remediation for PyPI installs ([10da6ab](https://github.com/LECOQQ/qbit-ops/commit/10da6ab1eb791c3461aedd91fd8cea91bdd78c49))
* **tui:** set a window title in plain capitals, not letter by letter ([3b8e103](https://github.com/LECOQQ/qbit-ops/commit/3b8e103c30de6d882ffbc6f3d10041f25ab344b7))
* **tui:** stamp a rate sample with the second that asked for it ([9940f46](https://github.com/LECOQQ/qbit-ops/commit/9940f463a9d0eed54c369c0fbbd25b3080099019))
* **tui:** stop a focus halo from erasing the field it marks ([970e678](https://github.com/LECOQQ/qbit-ops/commit/970e6787c10a73c78a0debaa1966140c4594249c))
* **tui:** stop a stale cell surviving the gesture that cleared it ([eb9660e](https://github.com/LECOQQ/qbit-ops/commit/eb9660e480f7c85790088325da5111a8a0444569))


### Performance Improvements

* **qbit-core,tui:** stop paying for work no filter ever asked for ([6050f66](https://github.com/LECOQQ/qbit-ops/commit/6050f666ec9a113e12b2cf756084bd3cd1469284))
* **trackers:** collapse the tracker scan when the server embeds them ([5e6c2ca](https://github.com/LECOQQ/qbit-ops/commit/5e6c2cafaf173e848944982949d11b7c9b795b90))
* **tui:** debounce the search so a burst costs one recompute, not nine ([a7640d9](https://github.com/LECOQQ/qbit-ops/commit/a7640d9986ac372014ffdf96e0ec1d61bb6404ec))


### Documentation

* **compose:** update compose example ([15abebc](https://github.com/LECOQQ/qbit-ops/commit/15abebc51935039e4caa2831ba2c0d3d686f1ae7))
* cut the prose that serves the fewest readers ([ac42b2e](https://github.com/LECOQQ/qbit-ops/commit/ac42b2ed50497fce161489463eff9efef10c58f4))
* **demo:** say what the environment is now, not what it was ([d8b945f](https://github.com/LECOQQ/qbit-ops/commit/d8b945f476de890e9864958dcdc67d39b7de4140))
* **init:** stop explaining the mechanism where nobody asked ([6520c8c](https://github.com/LECOQQ/qbit-ops/commit/6520c8cc19e8c226619ec4c959b2d4397b4b9580))
* **mcp:** present the MCP surface by what it does ([90cf426](https://github.com/LECOQQ/qbit-ops/commit/90cf426332174a42401315180b787976527d8c05))
* **mcp:** put the third surface in the document that describes them ([693b598](https://github.com/LECOQQ/qbit-ops/commit/693b5984cacc6bb521742c689d453687f43ef57d))
* open a backlog for known issues that were deferred ([75a46da](https://github.com/LECOQQ/qbit-ops/commit/75a46da41bac345a4d2eb80c0f6b0644ba6a790f))
* point every stale reference at what it actually names, and trim ([4ab0f8d](https://github.com/LECOQQ/qbit-ops/commit/4ab0f8d34cc803fbbe8d05e8604ad96e1311a752))
* point search references at the spec's delivered location ([676ed60](https://github.com/LECOQQ/qbit-ops/commit/676ed60ec4829fac404fa9eb10d50325a4410f0f))
* **readme:** add Homebrew and container badges ([5f266fa](https://github.com/LECOQQ/qbit-ops/commit/5f266fa342dc2aa91ff236d9df1983c28a1f6b26))
* **readme:** add PyPI badges and stop inlining the 53 MB demo GIF ([30ea1ca](https://github.com/LECOQQ/qbit-ops/commit/30ea1ca09b638d393b47ec20a5c3ac87792f60d6))
* **readme:** add the Homebrew install for macOS ([d53e5cf](https://github.com/LECOQQ/qbit-ops/commit/d53e5cf9bde0bd1de294ff57e271080205183255))
* **readme:** give each install path its own section ([fd69e2f](https://github.com/LECOQQ/qbit-ops/commit/fd69e2f9d3695c22ae5e7a52c7560f2316f65d21))
* **readme:** group the greatest hits, and name the four tracker moves ([3031a47](https://github.com/LECOQQ/qbit-ops/commit/3031a471890f158f8f669f1a3566645db7c69e18))
* **readme:** play the demo instead of linking to it ([48f9929](https://github.com/LECOQQ/qbit-ops/commit/48f9929e1266f5900222e12268c9094e4a464a73))
* **readme:** show the product, stop listing its parts ([fffbe01](https://github.com/LECOQQ/qbit-ops/commit/fffbe018018c8e17086b719dceb47641b5efae9e))
* **readme:** update readme, add docker distribution, add killer usecases ([672f07b](https://github.com/LECOQQ/qbit-ops/commit/672f07bce997d09a7d16551b1274c09f1bf1ff69))
* **roadmap:** add roadmap_archive, update roadmap w/ latest release ([16da055](https://github.com/LECOQQ/qbit-ops/commit/16da055643495f3dd941602d3666c0878f37ca42))
* **roadmap:** describe capabilities against the code, not the wording ([10282d1](https://github.com/LECOQQ/qbit-ops/commit/10282d1fc695d331e4c87dc4127adc1bbeb17b2b))
* **roadmap:** list every shipped capability under the current release ([60882fc](https://github.com/LECOQQ/qbit-ops/commit/60882fcbdd4a5ecbacc9cb9f1ce93e9598d1ee86))
* **roadmap:** mark the v0.5.0 items that have shipped ([573ad8b](https://github.com/LECOQQ/qbit-ops/commit/573ad8bbcdf14096ef8cd67805656469c3c64a18))
* **roadmap:** put each line where the code says it belongs ([17c971e](https://github.com/LECOQQ/qbit-ops/commit/17c971e8f6485aa47e11676d074b1477684c1d9e))
* **roadmap:** reconcile the map with what the code now does ([884efbb](https://github.com/LECOQQ/qbit-ops/commit/884efbb22dafbe7e552e4b20e3fc22bc6638d2f0))
* **source:** say what the code does, and say it once ([13ad3d6](https://github.com/LECOQQ/qbit-ops/commit/13ad3d61e2d9b0fe7e051fe71bf677a6d34e9018))
* **tests:** drop a numbering no document in this repository defines ([c50a630](https://github.com/LECOQQ/qbit-ops/commit/c50a6309d43b7a0923c966d93b05bbf782f3db1b))
* **tests:** drop references to a document no clone will ever have ([aea0d73](https://github.com/LECOQQ/qbit-ops/commit/aea0d73b5e4f347e5bf8ae0c4bf486e18cd8f8d8))
* **tests:** let the test name carry the scenario, as the budget says ([744a050](https://github.com/LECOQQ/qbit-ops/commit/744a050af8d44b7333a3498c401ceddc0f05c11d))
* **tests:** point the bulk spec reference at its delivered location ([ed7e2e5](https://github.com/LECOQQ/qbit-ops/commit/ed7e2e5d179718b16f19fec43fdf480a4291cd99))
* **tests:** point the throttle suite at the delivered spec ([8446b56](https://github.com/LECOQQ/qbit-ops/commit/8446b5696c0599ee1c2e54cb8f5512f7edf24a2c))
* **torrents:** document bulk rate limiting ([f28b94c](https://github.com/LECOQQ/qbit-ops/commit/f28b94ca7750365f21786c6976e410cd916997fa))

## [0.4.0](https://github.com/LECOQQ/qbit-ops/compare/v0.3.0...v0.4.0) (2026-08-13)


### Features

* **backup:** add additive category/tags/tracker restore from export ([ede907c](https://github.com/LECOQQ/qbit-ops/commit/ede907cba372e3e5cc4db870180ee91c416bfded))
* **dist:** publish qbit-ops to PyPI via Trusted Publishing ([70c48b1](https://github.com/LECOQQ/qbit-ops/commit/70c48b130d28eaffe3f9ea40bb027a41295885ac))
* **qbit-core:** add pure parsers for operator-typed quantities ([5aacbc1](https://github.com/LECOQQ/qbit-ops/commit/5aacbc1e713a168ed769c1ff58d27a22618f9b11))
* **qbit-core:** add the composable selection model and its validation ([979b871](https://github.com/LECOQQ/qbit-ops/commit/979b87108749f16323170c32096e1d1a737fd031))
* **qbit-core:** evaluate every cheap selection predicate ([9e5cfcc](https://github.com/LECOQQ/qbit-ops/commit/9e5cfcc1e4f002428b46e712248c4b8146917b66))
* **qbit-core:** report field absence explicitly for bounded predicates ([9a6c5ab](https://github.com/LECOQQ/qbit-ops/commit/9a6c5ab663877913f389c8f589f05653b5c309fe))
* **selection:** close the last filter gaps and drop the TUI refresh debt ([5a49bda](https://github.com/LECOQQ/qbit-ops/commit/5a49bdafdfcf5679d82173c9642eb73bcaadb3ba))
* **selection:** filter by completion date, on the observed -1 sentinel ([42f5411](https://github.com/LECOQQ/qbit-ops/commit/42f5411a0917afc0c3b0348108c4c7092a9f4cf8))
* **selection:** filter by inactivity, on observed last_activity semantics ([8f4a47b](https://github.com/LECOQQ/qbit-ops/commit/8f4a47b9aae619a3d216b95b56df18bac8fba18f))
* **tooling:** add worktree and documentation-consistency make targets ([00b7e9d](https://github.com/LECOQQ/qbit-ops/commit/00b7e9d87c4487b5dc213f0d0a973a052d7d042e))
* **torrents:** accept the composable filters on every bulk mutation ([69b5e1f](https://github.com/LECOQQ/qbit-ops/commit/69b5e1f88effa3f4eaa32237c6ea94f4e6cd4bd8))
* **torrents:** add .torrent import (file/dir/zip) via WebUI API ([cb1f01a](https://github.com/LECOQQ/qbit-ops/commit/cb1f01a8025ce277d8f4a2b82f91cc0e6359d945))
* **torrents:** add HIGH-risk destructive `torrents delete` ([24eb539](https://github.com/LECOQQ/qbit-ops/commit/24eb539a278255ea2e9bd25f240836275decd343))
* **torrents:** expose the composable cheap filters on `torrents list` ([0d56958](https://github.com/LECOQQ/qbit-ops/commit/0d56958a80da7dbfd2bf0fd4c9f7090b9c38119f))
* **torrents:** filter by tracker presence and excluded tracker hosts ([ffc3ecf](https://github.com/LECOQQ/qbit-ops/commit/ffc3ecfa29b9326e8ff88b61cb3ce49a6cba65be))
* **torrents:** serialize the composable filters and repeat --tracker ([cbcab49](https://github.com/LECOQQ/qbit-ops/commit/cbcab49186e89c7ad4a00e50637d56876ec8bb2a))
* **trackers:** scope add-if-present with torrent filters ([e294f5d](https://github.com/LECOQQ/qbit-ops/commit/e294f5d31fb52a6c8f126ad1af3738c9c4659bf4))
* **trackers:** scope every tracker operation with the composable filters ([c1c4f11](https://github.com/LECOQQ/qbit-ops/commit/c1c4f110926e00e5b6863fee38056f23edd10c68))
* **tui:** add instance-wide lifetime stats to the Overview panel ([8755339](https://github.com/LECOQQ/qbit-ops/commit/8755339e9ae7e71230fdf89ddb00ee036d5ae539))
* **version:** report qbit-ops, Python and qBittorrent versions ([4a53ea5](https://github.com/LECOQQ/qbit-ops/commit/4a53ea536f6cb1e0518d593f6d00b994796b87b2))


### Bug Fixes

* **qbit-core:** case-insensitive dedup and blank-hash validation in hash-based ops ([5bb3840](https://github.com/LECOQQ/qbit-ops/commit/5bb3840fca3ae1a02731dcd89e12f41dc8b60bed))
* **selection:** make tracker filters crash-proof and selection uniform ([da8f53b](https://github.com/LECOQQ/qbit-ops/commit/da8f53b29d898dca115c8e6139dc96fa7abb4339))
* **test:** run matrix containers as the host user, not a hardcoded uid ([d3fb98d](https://github.com/LECOQQ/qbit-ops/commit/d3fb98d356edff08de3620618e367c7b81bbf285))
* **trackers:** stop counting DHT/PeX/LSD as trackers ([af28e0e](https://github.com/LECOQQ/qbit-ops/commit/af28e0ec2b26cdcda7a79685994b5961fc78b278))
* **version:** keep --version silent during shell completion ([981785f](https://github.com/LECOQQ/qbit-ops/commit/981785fd1e9d171553778966258e0fee0d235f50))


### Performance Improvements

* **tests:** run the hermetic suites under pytest-xdist ([689205a](https://github.com/LECOQQ/qbit-ops/commit/689205abba0d97d952f01ade6ff601e858338e10))


### Documentation

* add philosophy ([bc1f695](https://github.com/LECOQQ/qbit-ops/commit/bc1f6957ff61bc036a31c8647a70dfbadd27ba37))
* add public product roadmap ([2cbdd5a](https://github.com/LECOQQ/qbit-ops/commit/2cbdd5ac29361d122eb84d4aab372a58363663f0))
* **readme:** add a *how is qbit-ops different* section ([79e4f02](https://github.com/LECOQQ/qbit-ops/commit/79e4f02eed13830e8d6d0a157cc76810604c5818))
* **readme:** add link to roadmap ([80a2784](https://github.com/LECOQQ/qbit-ops/commit/80a27849ce8499b2b909aa41a6598cbdcdef917f))
* **readme:** update assets, add qbittorrent-cli ([7aa1067](https://github.com/LECOQQ/qbit-ops/commit/7aa10675441f9ae4387786296f702931323ed646))

## [0.3.0](https://github.com/LECOQQ/qbit-ops/compare/v0.2.0...v0.3.0) (2026-08-02)


### Features

* **cli:** add progress bars for bulk actions and styled errors ([81d8fb0](https://github.com/LECOQQ/qbit-ops/commit/81d8fb0ce8e415ca9f929787898e0471f7b4bc16))
* **cli:** add Rich output and shell completion ([0a416a6](https://github.com/LECOQQ/qbit-ops/commit/0a416a60d1d7f16b6b3d3d812767e82a045318d5))
* **cli:** add transient interactive progress ([b70c31f](https://github.com/LECOQQ/qbit-ops/commit/b70c31f29b74538dd35bbb7d70d626e6fbeebd67))
* **cli:** unify read-only output formats ([3654d27](https://github.com/LECOQQ/qbit-ops/commit/3654d27c00ca9112d0cc148eaba2500eefcc1596))
* **doctor:** add structured diagnostic command ([4382ca0](https://github.com/LECOQQ/qbit-ops/commit/4382ca0728166ee63fdc6bd9bbd4bd23e9799166))
* **doctor:** report exact compatibility evidence ([93c60de](https://github.com/LECOQQ/qbit-ops/commit/93c60de40a4ecda4079ec3b363a1ae37c9b166f2))
* **execution:** add risk-based mutation policies ([b995e4c](https://github.com/LECOQQ/qbit-ops/commit/b995e4cdb622b81e7b726170368b07fa61b51957))
* **explain:** add evidence-based diagnostics ([3e5e749](https://github.com/LECOQQ/qbit-ops/commit/3e5e74963aac2bb968240e191c7ee51e77f41a72))
* **filters:** unify torrent selection ([7eb8cd3](https://github.com/LECOQQ/qbit-ops/commit/7eb8cd32bd802ca96fee601592f4534dfc2a93c5))
* **status:** add live watch mode ([5aa4ee1](https://github.com/LECOQQ/qbit-ops/commit/5aa4ee143e4fb7839bc344218b7b68d02f850804))
* **status:** add operational snapshot command ([a1aba02](https://github.com/LECOQQ/qbit-ops/commit/a1aba02fe4b1b08cd0e77c6b4674bbc68184b764))
* **torrents:** add hash-centric selection ([679759f](https://github.com/LECOQQ/qbit-ops/commit/679759fc67ec6715a781f1d3adde0d14e3a71391))
* **trackers:** add bulk passkey replacement command ([5080e93](https://github.com/LECOQQ/qbit-ops/commit/5080e9378a3c856182e3196d61ccbe36347a655f))
* **trackers:** add bulk passkey replacement command ([73c788a](https://github.com/LECOQQ/qbit-ops/commit/73c788a8984300bc699b3fd9d30b6787cbf71897))
* **trackers:** add structured status reporting ([e865f01](https://github.com/LECOQQ/qbit-ops/commit/e865f01fff8f1ff4b3252d118d7221d8c86de421))
* **tui:** add low-risk bulk actions ([6f23749](https://github.com/LECOQQ/qbit-ops/commit/6f237493f45c703991cecd7fd35faa3c1c8ac2b1))
* **tui:** add overview-first workspaces ([5a8cba2](https://github.com/LECOQQ/qbit-ops/commit/5a8cba22c1ed9bfcc6e94230261e05d52bfb7ff1))
* **tui:** add read-only torrent dashboard ([0bb46d3](https://github.com/LECOQQ/qbit-ops/commit/0bb46d3e211e2a9caf4b20c15d2859aa5faf1267))
* **tui:** complete read-only operator dashboard ([0a5d327](https://github.com/LECOQQ/qbit-ops/commit/0a5d32786dcfbeeec53a8bd8af7b62bae6d08635))
* **tui:** finalize torrent workspace and visual identity ([a754165](https://github.com/LECOQQ/qbit-ops/commit/a754165013a8ed67aab516226dd7497ec4f5cbc0))


### Bug Fixes

* **cli:** distinguish validation and runtime errors ([41831a4](https://github.com/LECOQQ/qbit-ops/commit/41831a48c25610fb1b61d63270c7ef67b6385fb5))
* **doctor:** remove overbroad qBittorrent support claim ([5d85401](https://github.com/LECOQQ/qbit-ops/commit/5d85401023c80a16aa2c719a4985b69a03ef10c3))
* **execution:** report truthful mutation outcomes ([8500f2e](https://github.com/LECOQQ/qbit-ops/commit/8500f2efe353bdc065a8fa4b49eaa926cbbd26c9))
* **package:** resolve version from installed metadata ([d983e05](https://github.com/LECOQQ/qbit-ops/commit/d983e0571d14444074285ae693ff3e76ac437bc7))
* **release:** restore version checker type safety ([64903c2](https://github.com/LECOQQ/qbit-ops/commit/64903c2150597d7448b706d001b79a1ab9d08f92))
* **security:** redact tracker secrets from all outputs ([b6901bd](https://github.com/LECOQQ/qbit-ops/commit/b6901bd23aefd687d5570c82f5d8cddd6325f503))
* **tests:** disabled forced rich color in CI ([6db95dc](https://github.com/LECOQQ/qbit-ops/commit/6db95dc0bf94250bcb49bafa7a86aa37cbe46efd))
* **tests:** fix cross-command, fix compatibility, doc-consistency ([5bd6d0a](https://github.com/LECOQQ/qbit-ops/commit/5bd6d0adb212ba0a21cf011303b12b8f2957e2c2))
* **tui:** close remaining mutation lifecycle gaps ([f091c23](https://github.com/LECOQQ/qbit-ops/commit/f091c233db74ed51436933639d81b469616c31e7))
* **tui:** fixed search bar ([559f592](https://github.com/LECOQQ/qbit-ops/commit/559f59200f521f4a34a00ff43b13a7c69aaa3277))
* **tui:** harden bulk mutation lifecycle ([2ddc5c3](https://github.com/LECOQQ/qbit-ops/commit/2ddc5c3ef8d38e0764d7271039dedda6814a6a4f))
* **tui:** keep remote work off the event loop ([d7c5e4a](https://github.com/LECOQQ/qbit-ops/commit/d7c5e4ab75414ff6754ea1e42e2bd05ac4284ded))
* **tui:** polish contextual controls and rendering ([160026c](https://github.com/LECOQQ/qbit-ops/commit/160026c11ac7964103a5b61792ca562e82888607))
* **tui:** stabilize table events and controls ([6342cf9](https://github.com/LECOQQ/qbit-ops/commit/6342cf93f747b3f2fbee2f82180fc014b5af0c97))
* **version:** fixed version badge & sync venv ([36ecbb1](https://github.com/LECOQQ/qbit-ops/commit/36ecbb137160f04e85a98cc2a313824f6227e74c))
* **vhs:** update timelines ([b4fb35e](https://github.com/LECOQQ/qbit-ops/commit/b4fb35e4762eb33475547704f48ca0c8b6008a9c))


### Performance Improvements

* **tui:** reduce torrent workspace latency ([d522329](https://github.com/LECOQQ/qbit-ops/commit/d522329c188229ed46c50f94be99a914dc9a32c0))


### Documentation

* simplify README and doc set ([e2ae6e2](https://github.com/LECOQQ/qbit-ops/commit/e2ae6e2c9373b8b658b85b11d30cb0b151dea870))
* **testing:** add tracked testing tier policy ([d82c9bc](https://github.com/LECOQQ/qbit-ops/commit/d82c9bc6eb5335983ccdd146f86ca646e791c5f4))

## [0.2.0](https://github.com/LECOQQ/qbit-ops/compare/v0.1.0...v0.2.0) (2026-06-14)


### Features

* **backup:** add export diff command ([ac754d3](https://github.com/LECOQQ/qbit-ops/commit/ac754d397b8dee7cce6af7c8471a83631b5afdf1))
* **backup:** add full export and harmonize audit JSON output ([dcc2aa5](https://github.com/LECOQQ/qbit-ops/commit/dcc2aa5d789347ee920c647e764eeeaa8f32d88e))
* **cli:** add config doctor and torrent listing ([90ec246](https://github.com/LECOQQ/qbit-ops/commit/90ec2468731b3f38a7e44b820f82cc8fea50646c))
* **torrents:** add bulk pause, resume and reannounce ([7fa2c0f](https://github.com/LECOQQ/qbit-ops/commit/7fa2c0f3e476850836ddf73fb40b03257cf153ba))
* **torrents:** add bulk start ([74cce6c](https://github.com/LECOQQ/qbit-ops/commit/74cce6cc0e1febb740dddc4236cd5b286c5160d7))
* **torrents:** add category listing and filtering ([6e8484b](https://github.com/LECOQQ/qbit-ops/commit/6e8484b70b7cfc2894d8b399cf406ee2f57e0a8e))
* **torrents:** add inspect command ([f7c7b27](https://github.com/LECOQQ/qbit-ops/commit/f7c7b27817aa505f1e1330e73261d36e2fe4fce1))
* **torrents:** add name search to inspect command ([ed8e6a2](https://github.com/LECOQQ/qbit-ops/commit/ed8e6a2dc77929ce5547846bae33f44d7f5cf5c5))
* **torrents:** add tracker filter to list command ([112fecd](https://github.com/LECOQQ/qbit-ops/commit/112fecd18383f2c37562ceccb7c213be321f11b3))
* **torrents:** added --all for bulk operations ([b7066b4](https://github.com/LECOQQ/qbit-ops/commit/b7066b4846c42ebf20fb9fe4100af77d6b7fb4c1))
* **trackers:** add bulk tracker replacement ([2a6da4d](https://github.com/LECOQQ/qbit-ops/commit/2a6da4d3e542454797fbf60c666a17726402ae3c))
* **trackers:** add health audit command ([369bb56](https://github.com/LECOQQ/qbit-ops/commit/369bb565b226e3ab7c908a0cc1770f64e8ad9ba2))
* **trackers:** add inspect, export and verbose output ([6c8513a](https://github.com/LECOQQ/qbit-ops/commit/6c8513a0cc6fc8e29e4c8f2db2d21afabf272a55))
* **trackers:** added exit codes ([e7664e2](https://github.com/LECOQQ/qbit-ops/commit/e7664e234ade0ea2e32309c49a0b1681168523f9))


### Documentation

* updated badges and removed version section ([d57d935](https://github.com/LECOQQ/qbit-ops/commit/d57d9358c2da7e57fd985368ee24a675a81323cc))

## 0.1.0 (2026-06-13)


### Features

* **ci:** added simple ci (check+tests) ([5bfc03a](https://github.com/LECOQQ/qbit-ops/commit/5bfc03a7677084460b18aec3ac0ae3ceda1bd95d))
* **pipx:** added pipx installation instructions ([38137d1](https://github.com/LECOQQ/qbit-ops/commit/38137d1c867046a78f42a3e45b88fe124752a351))


### Bug Fixes

* **ci:** fixed make recipe for ci ([2061e1a](https://github.com/LECOQQ/qbit-ops/commit/2061e1a4a9aa43517e02de43f859f9ed02a45951))


### Documentation

* added a changelog ([7431d0d](https://github.com/LECOQQ/qbit-ops/commit/7431d0d0171a37ca889b9cf44669b6ce3f2c1594))
* **readme:** added status badges ([5d56943](https://github.com/LECOQQ/qbit-ops/commit/5d569436e7bddfbc4915f8273b548382f19535d4))
* **version:** removed version file ([32a7848](https://github.com/LECOQQ/qbit-ops/commit/32a7848ed365720208365d26fc2e71633d436998))
