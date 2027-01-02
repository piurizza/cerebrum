# Changelog

## [1.1.0](https://github.com/piurizza/cerebrum/compare/v1.0.2...v1.1.0) (2027-01-02)


### Features

* tell assistants which found notes are due for review ([#217](https://github.com/piurizza/cerebrum/issues/217)) ([a5248f7](https://github.com/piurizza/cerebrum/commit/a5248f749479f305a72580de1d1958aae89fc2b9))


### Bug Fixes

* keep recall quiet when no note answers the prompt ([#215](https://github.com/piurizza/cerebrum/issues/215)) ([2436f6a](https://github.com/piurizza/cerebrum/commit/2436f6a4638af0ec2d43eced309a1ded304afa6c))
* no failed requests when many assistants ask at once, and a check of each version before its release ([#219](https://github.com/piurizza/cerebrum/issues/219)) ([319263b](https://github.com/piurizza/cerebrum/commit/319263b47c3e43c964859302ea8dea19cfcd01ee))


### Performance Improvements

* search faster with one process ([#218](https://github.com/piurizza/cerebrum/issues/218)) ([539480c](https://github.com/piurizza/cerebrum/commit/539480ce2cac04ae88e4d96e96934fc0967b020c))

## [1.0.2](https://github.com/piurizza/cerebrum/compare/v1.0.1...v1.0.2) (2026-12-30)


### Bug Fixes

* build a damaged search index again from the notes ([91c2a29](https://github.com/piurizza/cerebrum/commit/91c2a29ba4f9288bdfa43309d90469d2d665a5e5))
* keep the search index whole in folders that Docker Desktop shares ([#213](https://github.com/piurizza/cerebrum/issues/213)) ([91c2a29](https://github.com/piurizza/cerebrum/commit/91c2a29ba4f9288bdfa43309d90469d2d665a5e5))
* start the database with COMPOSE_PROFILES=semantic ([91c2a29](https://github.com/piurizza/cerebrum/commit/91c2a29ba4f9288bdfa43309d90469d2d665a5e5))

## [1.0.1](https://github.com/piurizza/cerebrum/compare/v1.0.0...v1.0.1) (2026-12-29)


### Bug Fixes

* don't take a vault that is opened anew for a removed one ([8575de1](https://github.com/piurizza/cerebrum/commit/8575de153d31ec03e029305d11dc6a58ed33d5c4))
* keep watching a vault after a file whose name can't be read ([a6e55c2](https://github.com/piurizza/cerebrum/commit/a6e55c2dd0bb90bd67317852b3d7d60542fdf495))
* let an agent's first call to a new vault wait for its index ([#210](https://github.com/piurizza/cerebrum/issues/210)) ([a6e55c2](https://github.com/piurizza/cerebrum/commit/a6e55c2dd0bb90bd67317852b3d7d60542fdf495))
* tell agents to try again later while the database is away ([#209](https://github.com/piurizza/cerebrum/issues/209)) ([8575de1](https://github.com/piurizza/cerebrum/commit/8575de153d31ec03e029305d11dc6a58ed33d5c4))

## [1.0.0](https://github.com/piurizza/cerebrum/compare/v0.10.1...v1.0.0) (2026-12-29)


### ⚠ BREAKING CHANGES

* Cerebrum needs a PostgreSQL database, 16 or newer. The install script and Compose set one up; a hand install needs a password for it in `.env`. Accounts, settings and history of 0.9 and 0.10 are copied at the first start. A backup of the folders alone no longer has the accounts. See the upgrade notes of 1.0.0.

### Features

* Cerebrum 1.0, on PostgreSQL and with several server processes ([#206](https://github.com/piurizza/cerebrum/issues/206)) ([ddee0fb](https://github.com/piurizza/cerebrum/commit/ddee0fbb487022e7a893f707feb1fd4be3f5e751))
* copy the accounts, settings and note history of 0.10 at the first start ([ddee0fb](https://github.com/piurizza/cerebrum/commit/ddee0fbb487022e7a893f707feb1fd4be3f5e751))
* put a backup back with a command ([ddee0fb](https://github.com/piurizza/cerebrum/commit/ddee0fbb487022e7a893f707feb1fd4be3f5e751))
* **search:** fast ranking, recall, spelling and snippets in large vaults ([ddee0fb](https://github.com/piurizza/cerebrum/commit/ddee0fbb487022e7a893f707feb1fd4be3f5e751))
* several server processes answer at once, and share settings, vaults and limits ([ddee0fb](https://github.com/piurizza/cerebrum/commit/ddee0fbb487022e7a893f707feb1fd4be3f5e751))
* use a PostgreSQL server of your own ([ddee0fb](https://github.com/piurizza/cerebrum/commit/ddee0fbb487022e7a893f707feb1fd4be3f5e751))


### Bug Fixes

* a sign-in with the old password can't outlive a password reset ([#208](https://github.com/piurizza/cerebrum/issues/208)) ([51b4169](https://github.com/piurizza/cerebrum/commit/51b416978ced2d92eae7d1768a49e5e6b3c86311))
* finish the links of a moved note when its process dies ([ddee0fb](https://github.com/piurizza/cerebrum/commit/ddee0fbb487022e7a893f707feb1fd4be3f5e751))
* keep a password reset that is made while the password is changed ([ddee0fb](https://github.com/piurizza/cerebrum/commit/ddee0fbb487022e7a893f707feb1fd4be3f5e751))
* refuse a Docker Compose that would leave the database out ([ddee0fb](https://github.com/piurizza/cerebrum/commit/ddee0fbb487022e7a893f707feb1fd4be3f5e751))
* start on a PostgreSQL server with another date format ([51b4169](https://github.com/piurizza/cerebrum/commit/51b416978ced2d92eae7d1768a49e5e6b3c86311))

## [0.10.1](https://github.com/piurizza/cerebrum/compare/v0.10.0...v0.10.1) (2026-12-27)


### Bug Fixes

* find a replaced backend within seconds ([#193](https://github.com/piurizza/cerebrum/issues/193)) ([235a0bc](https://github.com/piurizza/cerebrum/commit/235a0bc6352528a003bfb4f9ef8056c95e155b7f))


### Performance Improvements

* run the server on Python 3.15 ([#187](https://github.com/piurizza/cerebrum/issues/187)) ([eff0de3](https://github.com/piurizza/cerebrum/commit/eff0de3441bf13d48aafdc078c2fc545a04c5aa3))

## [0.10.0](https://github.com/piurizza/cerebrum/compare/v0.9.0...v0.10.0) (2026-12-26)


### Features

* make search answers shorter for assistants ([#183](https://github.com/piurizza/cerebrum/issues/183)) ([b0b9086](https://github.com/piurizza/cerebrum/commit/b0b90862db0dbce328c9b2c7a0272566a91d7358))
* offer a small tool set for memory agents ([#184](https://github.com/piurizza/cerebrum/issues/184)) ([efeaa27](https://github.com/piurizza/cerebrum/commit/efeaa27f2c19742d163b3fc944e1e6b817b24dc3))
* read one section of a long note ([#181](https://github.com/piurizza/cerebrum/issues/181)) ([c71d3c9](https://github.com/piurizza/cerebrum/commit/c71d3c9db35fd5516f30ef7868b61574ae1bde62))


### Bug Fixes

* rank the exact word above longer ones, and shorten the note lists ([#186](https://github.com/piurizza/cerebrum/issues/186)) ([8de22d2](https://github.com/piurizza/cerebrum/commit/8de22d2f8e5b988361052a4d42c4d6ed5fe4b766))


### Performance Improvements

* answer assistants' tool calls faster ([#185](https://github.com/piurizza/cerebrum/issues/185)) ([03fee5b](https://github.com/piurizza/cerebrum/commit/03fee5b633c42e035373542823428d29bdff6ef8))

## [0.9.0](https://github.com/piurizza/cerebrum/compare/v0.8.0...v0.9.0) (2026-12-26)


### ⚠ BREAKING CHANGES

* bound every answer of the MCP reading tools ([#130](https://github.com/piurizza/cerebrum/issues/130))
* the MCP tool `update-note` requires `base_version` (pass `*` for the old behaviour), `get-note` returns two text blocks, and write answers end with the note's version.

### Features

* a backup command, a poll interval and the API description ([#167](https://github.com/piurizza/cerebrum/issues/167)) ([a4d229e](https://github.com/piurizza/cerebrum/commit/a4d229ef0773750b5ca072885bd629c5ae8fc335))
* a board of task notes, with a column for each status ([#163](https://github.com/piurizza/cerebrum/issues/163)) ([3733ce7](https://github.com/piurizza/cerebrum/commit/3733ce728c7d050be169446985bdd4e9feafb4fd))
* a new install keeps the accounts outside the notes folder ([#161](https://github.com/piurizza/cerebrum/issues/161)) ([0108e21](https://github.com/piurizza/cerebrum/commit/0108e212415b45812d2a4eee90f572825653f8ad))
* a new password by a link, and reactivating or erasing an account ([#159](https://github.com/piurizza/cerebrum/issues/159)) ([477d29c](https://github.com/piurizza/cerebrum/commit/477d29c530ac5f8cf3b42caa3d04b9adb711ed75))
* API tokens that end, or are for certain vaults only ([#153](https://github.com/piurizza/cerebrum/issues/153)) ([7a27e13](https://github.com/piurizza/cerebrum/commit/7a27e1374426db7b92a9d3e864c67261ab6ecb96))
* attach PDF, Office and CSV files to a note ([#160](https://github.com/piurizza/cerebrum/issues/160)) ([4553c70](https://github.com/piurizza/cerebrum/commit/4553c7039ec8d654e2b87e28ac79d861d5c871c2))
* bound every answer of the MCP reading tools ([#130](https://github.com/piurizza/cerebrum/issues/130)) ([a336211](https://github.com/piurizza/cerebrum/commit/a33621183fcb348b5a829bad5e402afbed899366))
* edit instance settings and vault preferences in the app ([#109](https://github.com/piurizza/cerebrum/issues/109)) ([ce93237](https://github.com/piurizza/cerebrum/commit/ce93237f8ab22bbdefe94076ace15a31921b58bc))
* errors of the API have a code, and bad paths and texts are refused ([#164](https://github.com/piurizza/cerebrum/issues/164)) ([f7b2191](https://github.com/piurizza/cerebrum/commit/f7b2191afa7917d6938b54a636a53b4f235ca3ae))
* filter the activity log by action and path ([#125](https://github.com/piurizza/cerebrum/issues/125)) ([fb748ea](https://github.com/piurizza/cerebrum/commit/fb748ea6ae40af3f93ed4001e78ac63553a7ddb9))
* give a vault to a group of the sign-in provider ([#157](https://github.com/piurizza/cerebrum/issues/157)) ([920e0b3](https://github.com/piurizza/cerebrum/commit/920e0b3bda0c6160ca8ffc43bd01e4c4951b608f))
* give the notes that answer a whole prompt ([#144](https://github.com/piurizza/cerebrum/issues/144)) ([b064026](https://github.com/piurizza/cerebrum/commit/b064026d2f4ed10d53c9bb388074acd19055662c))
* keep a note's buttons and the main pages in reach ([#177](https://github.com/piurizza/cerebrum/issues/177)) ([181824d](https://github.com/piurizza/cerebrum/commit/181824dd0b34a7e71eb2fc93a44fe1faca9a1c5b))
* keep agents' MCP search keyword-only with CEREBRUM_MCP_SEARCH_BY_MEANING ([#110](https://github.com/piurizza/cerebrum/issues/110)) ([30a8678](https://github.com/piurizza/cerebrum/commit/30a867844060070526d1c810450d49b5311db6ae))
* keep deleted notes in a trash for 30 days ([#140](https://github.com/piurizza/cerebrum/issues/140)) ([bcaa4cc](https://github.com/piurizza/cerebrum/commit/bcaa4ccc5735bd0edcbc22be5707fef0bb5845f3))
* keep every version of a note ([#146](https://github.com/piurizza/cerebrum/issues/146)) ([851dc17](https://github.com/piurizza/cerebrum/commit/851dc177e10c74642551fa538d295443acf3d6d6))
* keep unsaved text, and say when an open note changed ([#172](https://github.com/piurizza/cerebrum/issues/172)) ([dc9f6b2](https://github.com/piurizza/cerebrum/commit/dc9f6b2530a5ad67b05e33864b0cf373b1290b3c))
* limit requests and wrong passwords per address, not per account ([#154](https://github.com/piurizza/cerebrum/issues/154)) ([33f3e72](https://github.com/piurizza/cerebrum/commit/33f3e72aa2775451b723d09f6318eb35f6d6b339))
* list and repair notes with broken frontmatter ([#121](https://github.com/piurizza/cerebrum/issues/121)) ([e0f9d2b](https://github.com/piurizza/cerebrum/commit/e0f9d2bfcefef16dc405078c980f60994cdf2ded))
* list the notes to review and set a note's properties ([#152](https://github.com/piurizza/cerebrum/issues/152)) ([7eb3ead](https://github.com/piurizza/cerebrum/commit/7eb3ead6d6089e9b09e4c4cbe1b784a67c78b27f))
* list what changed in a vault since a cursor ([#149](https://github.com/piurizza/cerebrum/issues/149)) ([8718cfd](https://github.com/piurizza/cerebrum/commit/8718cfdb9d60ad80f046ac9c999203d0798068a2))
* list, restore and purge deleted notes in the web app ([#141](https://github.com/piurizza/cerebrum/issues/141)) ([3f2b529](https://github.com/piurizza/cerebrum/commit/3f2b52980faeeb871560c60038711c68b6c8ce13))
* log who reads which note, for a vault an admin chooses ([#162](https://github.com/piurizza/cerebrum/issues/162)) ([1ba2be6](https://github.com/piurizza/cerebrum/commit/1ba2be67c1810492f15c02447cf93709c25827ed))
* name the notes in the graph and give the editor the theme's look ([#179](https://github.com/piurizza/cerebrum/issues/179)) ([3406d1f](https://github.com/piurizza/cerebrum/commit/3406d1fa52c9d75af08b851bb300075c48dec975))
* placeholders in templates, and a heading of one's own for daily notes ([#169](https://github.com/piurizza/cerebrum/issues/169)) ([d7929d1](https://github.com/piurizza/cerebrum/commit/d7929d1ac4f67059d49bd109a95cb67dff81aab3))
* propose a change to a note instead of being refused ([#156](https://github.com/piurizza/cerebrum/issues/156)) ([7fdc289](https://github.com/piurizza/cerebrum/commit/7fdc289ac7186f237932fea8afdc1c0d104e45b6))
* read and restore older versions of a note ([#147](https://github.com/piurizza/cerebrum/issues/147)) ([1f93fab](https://github.com/piurizza/cerebrum/commit/1f93fabae91ffe3a4163e43c7dfafb3ce334dcb3))
* read long lists a page at a time over the API ([#131](https://github.com/piurizza/cerebrum/issues/131)) ([9795b5c](https://github.com/piurizza/cerebrum/commit/9795b5c7009839a3e360950187b8e293f21ccdfb))
* refuse a stale replace over MCP ([#113](https://github.com/piurizza/cerebrum/issues/113)) ([a37e5e7](https://github.com/piurizza/cerebrum/commit/a37e5e7e556805c6d82925addb0aa9d7a28306ae))
* rename a folder, with the links to its notes ([#171](https://github.com/piurizza/cerebrum/issues/171)) ([2828e40](https://github.com/piurizza/cerebrum/commit/2828e4069e433006a56152a49f4a6f88d13bcab8))
* rename a tag in every note ([#170](https://github.com/piurizza/cerebrum/issues/170)) ([a3f6571](https://github.com/piurizza/cerebrum/commit/a3f657171aca8b7870817bde0b22e661b0c85255))
* rename and move notes over MCP ([#136](https://github.com/piurizza/cerebrum/issues/136)) ([ce5240a](https://github.com/piurizza/cerebrum/commit/ce5240adf9e0c8d885a27281ce3a9b880a3943b0))
* report the running version and commit ([#128](https://github.com/piurizza/cerebrum/issues/128)) ([660f9b9](https://github.com/piurizza/cerebrum/commit/660f9b9cb80f2fce613af8865929c3834faa643e))
* say how each search hit matched, and let a search be narrowed ([#138](https://github.com/piurizza/cerebrum/issues/138)) ([dafc2bf](https://github.com/piurizza/cerebrum/commit/dafc2bfa96bcdfaf0d46875b6a76807668f3d7c6))
* say whether ticking a task changed it ([#139](https://github.com/piurizza/cerebrum/issues/139)) ([2c59a2c](https://github.com/piurizza/cerebrum/commit/2c59a2ca9eda9795a018d1a65149be6ef80558bd))
* search finds deployment for deploy, and near words when it finds nothing ([#166](https://github.com/piurizza/cerebrum/issues/166)) ([246781c](https://github.com/piurizza/cerebrum/commit/246781c3fd920fefea0371523c1192f4006d7c77))
* search for exact phrases and ids ([#137](https://github.com/piurizza/cerebrum/issues/137)) ([42b65fe](https://github.com/piurizza/cerebrum/commit/42b65fe44f3146a71cb4ff7cfae4f61a1d206123))
* search notes by their frontmatter ([#150](https://github.com/piurizza/cerebrum/issues/150)) ([e05b313](https://github.com/piurizza/cerebrum/commit/e05b313a052a4f9931969a34a4f02cde9511b771))
* search several vaults in one call ([#143](https://github.com/piurizza/cerebrum/issues/143)) ([b4a6887](https://github.com/piurizza/cerebrum/commit/b4a6887379b236852c72dcb17da092379bb1964a))
* show due dates as labels and make a phone's board swipe ([#178](https://github.com/piurizza/cerebrum/issues/178)) ([37d844d](https://github.com/piurizza/cerebrum/commit/37d844df6f8867a207325fda13b8c076c3be62ea))
* tasks in progress, and the heading and indent of a task ([#168](https://github.com/piurizza/cerebrum/issues/168)) ([6f62233](https://github.com/piurizza/cerebrum/commit/6f622331915c1c9ec3d775fe944e7eaddd7908c9))
* tell an admin, and Prometheus, how the server is doing ([#155](https://github.com/piurizza/cerebrum/issues/155)) ([6f52640](https://github.com/piurizza/cerebrum/commit/6f526407d619af40b8ea2e475402bdcce43b1ad5))
* tell replaced and repeated notes apart ([#151](https://github.com/piurizza/cerebrum/issues/151)) ([ce9180a](https://github.com/piurizza/cerebrum/commit/ce9180a95bc9c6d9da9174d565e05dbcf823a819))
* the log says who was refused what, and from which address ([#165](https://github.com/piurizza/cerebrum/issues/165)) ([ac45a18](https://github.com/piurizza/cerebrum/commit/ac45a180b1a3c5f422f8b45093935d38adc4eae8))
* vaults that an admin reads only with a rule ([#158](https://github.com/piurizza/cerebrum/issues/158)) ([053209c](https://github.com/piurizza/cerebrum/commit/053209c521e0f9b2ab32fc43a23cf2e03cca220b))
* **web:** show a note's history and restore a version ([#148](https://github.com/piurizza/cerebrum/issues/148)) ([2e7e395](https://github.com/piurizza/cerebrum/commit/2e7e3956145eb6e7c75ed0728fe804cc3ca5701b))


### Bug Fixes

* a killed server or a full disk no longer empties a note ([#175](https://github.com/piurizza/cerebrum/issues/175)) ([4478cb6](https://github.com/piurizza/cerebrum/commit/4478cb67f43ca4c47c9e7852229ff57ad64c7d1f))
* change only Cerebrum's own lines when saving a note ([#119](https://github.com/piurizza/cerebrum/issues/119)) ([c6b66ea](https://github.com/piurizza/cerebrum/commit/c6b66ea19370bd2b8157fc227cc7f95ec7066084))
* **deps:** clear the dependency scan's advisories ([#115](https://github.com/piurizza/cerebrum/issues/115)) ([98f93e5](https://github.com/piurizza/cerebrum/commit/98f93e5ea4134d386efc2ae76ac83d5f639202d6))
* end the session on the server at logout ([#123](https://github.com/piurizza/cerebrum/issues/123)) ([d793d40](https://github.com/piurizza/cerebrum/commit/d793d40768a97b0265700184ec253a6bc64faed6))
* give no version after an append or edit over MCP ([#117](https://github.com/piurizza/cerebrum/issues/117)) ([832e662](https://github.com/piurizza/cerebrum/commit/832e6627f7df7db33f253de5b3061b217c4c8df7))
* keep a note's front matter on save ([#118](https://github.com/piurizza/cerebrum/issues/118)) ([826bbfe](https://github.com/piurizza/cerebrum/commit/826bbfe2941e605927c34d4f435205cd871ffd5e))
* keep links right when a folder or a self-linking note is renamed ([#134](https://github.com/piurizza/cerebrum/issues/134)) ([36c507e](https://github.com/piurizza/cerebrum/commit/36c507ec3a4957ec452f088c05ff50da23cdc6be))
* keep text between rules, and add nothing on a rename ([#122](https://github.com/piurizza/cerebrum/issues/122)) ([2ff83e0](https://github.com/piurizza/cerebrum/commit/2ff83e07e84caefb5f9cca1de621e8fbf39fbb09))
* keep the app working when the backend's address changes ([#114](https://github.com/piurizza/cerebrum/issues/114)) ([0ecb13b](https://github.com/piurizza/cerebrum/commit/0ecb13badac2ea082ccef7d652206ed7856a39b9))
* refuse a vault rule on an admin account ([#126](https://github.com/piurizza/cerebrum/issues/126)) ([db7295f](https://github.com/piurizza/cerebrum/commit/db7295f79cff5c3d00f774bdc35f2448c5bcf14b))
* refuse to save notes in hidden folders ([#120](https://github.com/piurizza/cerebrum/issues/120)) ([9607a33](https://github.com/piurizza/cerebrum/commit/9607a33c6c375ddf58dfb854627a5d9c7c6e1d30))
* refuse unknown query parameters on list routes ([#124](https://github.com/piurizza/cerebrum/issues/124)) ([1a3da70](https://github.com/piurizza/cerebrum/commit/1a3da70dd967a68a6061cd05caca769013e716fa))
* show every page in the menu, and dialogs whole on a phone ([#173](https://github.com/piurizza/cerebrum/issues/173)) ([8b51e02](https://github.com/piurizza/cerebrum/commit/8b51e02e5b046888db98e1e0ab8e9cf2b5dd4168))
* stop offering the propose level until proposals exist ([#127](https://github.com/piurizza/cerebrum/issues/127)) ([4ccdf49](https://github.com/piurizza/cerebrum/commit/4ccdf499170ab6db7715773055c17a535b690dcf))
* wait for background work before closing the databases ([#132](https://github.com/piurizza/cerebrum/issues/132)) ([d23ca38](https://github.com/piurizza/cerebrum/commit/d23ca3804892835115dbe82b9d7c6fb81b9f9a34))
* what the last review before 0.9.0 found ([#180](https://github.com/piurizza/cerebrum/issues/180)) ([0af9e0d](https://github.com/piurizza/cerebrum/commit/0af9e0d975f92956d14f2b69368cc6af86d24a50))


### Performance Improvements

* agents' calls skip the REST routes, and a save is indexed once ([#174](https://github.com/piurizza/cerebrum/issues/174)) ([cd9d5fd](https://github.com/piurizza/cerebrum/commit/cd9d5fd596a7c8a534c31bcff783b387ee4047c0))
* read only the notes a rename can concern ([#133](https://github.com/piurizza/cerebrum/issues/133)) ([2fa68b5](https://github.com/piurizza/cerebrum/commit/2fa68b57e067cb71f9c720f46826d353898bfc8e))

## [0.8.0](https://github.com/piurizza/cerebrum/compare/v0.7.1...v0.8.0) (2026-12-13)


### Features

* index vaults in the background, and index v5 ([#107](https://github.com/piurizza/cerebrum/issues/107)) ([cb6a6a7](https://github.com/piurizza/cerebrum/commit/cb6a6a772084da7f3e011a40d8f3614e830b8b76))
* semantic search, hybrid with keyword search ([d8d9287](https://github.com/piurizza/cerebrum/commit/d8d9287f8433bdd6b3500f82063f8091b3f2deca))
* vault role ladder, owner-managed access and stable vault identity ([#105](https://github.com/piurizza/cerebrum/issues/105)) ([15d8fa2](https://github.com/piurizza/cerebrum/commit/15d8fa2b77371e778688e1ddcca39ea906a0769b))

## [0.7.1](https://github.com/piurizza/cerebrum/compare/v0.7.0...v0.7.1) (2026-12-11)


### Features

* Settings tabs and six colour themes ([#101](https://github.com/piurizza/cerebrum/issues/101)) ([5676823](https://github.com/piurizza/cerebrum/commit/5676823ad27ec2ed144bfe778b0964f54d18d8d5))


### Bug Fixes

* security policy, closed CORS, agent token rule, and lighter serving ([#102](https://github.com/piurizza/cerebrum/issues/102)) ([2b24f19](https://github.com/piurizza/cerebrum/commit/2b24f190b7d591ced825ff21b2498f1c9deb94f7))

## [0.7.0](https://github.com/piurizza/cerebrum/compare/v0.6.0...v0.7.0) (2026-12-11)


### Features

* agent recall through search ([#100](https://github.com/piurizza/cerebrum/issues/100)) ([8663e54](https://github.com/piurizza/cerebrum/commit/8663e54325d789cc80164867b8b311bd8ce6dca3))
* create, remove and restore vaults without restarting ([#99](https://github.com/piurizza/cerebrum/issues/99)) ([904b168](https://github.com/piurizza/cerebrum/commit/904b16819db86f47fd4965110847cb3a34dd43e5))
* open a chosen note when a vault is opened ([#94](https://github.com/piurizza/cerebrum/issues/94)) ([02e3434](https://github.com/piurizza/cerebrum/commit/02e34345f9f81ff38cdd69ba4bdbed987bd76016))
* opt-in activity log with retention and CSV export ([#98](https://github.com/piurizza/cerebrum/issues/98)) ([74087b1](https://github.com/piurizza/cerebrum/commit/74087b11d6a65ddabe50b2c9dcfa04e7277384be))
* per-account vault access, agent accounts and read-only tokens ([#96](https://github.com/piurizza/cerebrum/issues/96)) ([d2ea0a7](https://github.com/piurizza/cerebrum/commit/d2ea0a700c914d40539e287bd14076d4e72cb9f6))


### Bug Fixes

* **deps:** bump serde_json to 1.0.157 for three new advisories ([#97](https://github.com/piurizza/cerebrum/issues/97)) ([f94fdca](https://github.com/piurizza/cerebrum/commit/f94fdcad02abd21ac811a029725ab5a0321f72f5))

## [0.6.0](https://github.com/piurizza/cerebrum/compare/v0.5.0...v0.6.0) (2026-12-06)


### Features

* serve several vaults from one server behind one login ([#89](https://github.com/piurizza/cerebrum/issues/89)) ([7cc03ff](https://github.com/piurizza/cerebrum/commit/7cc03ffb4e3af969672baf1816a9bec9a001633e))


### Bug Fixes

* **deps:** update every dependency with a known vulnerability ([#91](https://github.com/piurizza/cerebrum/issues/91)) ([756c9d3](https://github.com/piurizza/cerebrum/commit/756c9d3aa9135e09112921543cb319065dfe64d5))

## [0.5.0](https://github.com/piurizza/cerebrum/compare/v0.4.0...v0.5.0) (2026-10-27)


### ⚠ BREAKING CHANGES

* ignore hidden folders and files when indexing and watching the vault ([#68](https://github.com/piurizza/cerebrum/issues/68))

### Features

* a working task list you can add to, tick and filter ([#83](https://github.com/piurizza/cerebrum/issues/83)) ([f5065e8](https://github.com/piurizza/cerebrum/commit/f5065e8cd125e1edbf26e287959aa7debc107a4b))
* **auth:** sign in with an OpenID Connect provider ([#65](https://github.com/piurizza/cerebrum/issues/65)) ([ac47a0f](https://github.com/piurizza/cerebrum/commit/ac47a0fabe46aa76a66d9b7ca777bc45aac66351))
* **desktop:** switch servers from the app's menu ([#80](https://github.com/piurizza/cerebrum/issues/80)) ([0e23359](https://github.com/piurizza/cerebrum/commit/0e23359727ec547ed6134e4fd46760aaffe56e83))
* **frontend:** a Home link back to the tag front page ([#81](https://github.com/piurizza/cerebrum/issues/81)) ([cdbc1c5](https://github.com/piurizza/cerebrum/commit/cdbc1c54baf6c2209a5dd00ae94845e298ad4843))
* ignore hidden folders and files when indexing and watching the vault ([#68](https://github.com/piurizza/cerebrum/issues/68)) ([f772e2a](https://github.com/piurizza/cerebrum/commit/f772e2a5ccfc9a7131cc099b77b75b4eead8932d))
* make the accounts database location configurable (CEREBRUM_AUTH_DB_PATH) ([#64](https://github.com/piurizza/cerebrum/issues/64)) ([fdb1ee6](https://github.com/piurizza/cerebrum/commit/fdb1ee632755e8cab4f56e1f4970ea7750f90434))
* pick tags in the search box and browse them on the front page ([#71](https://github.com/piurizza/cerebrum/issues/71)) ([a790290](https://github.com/piurizza/cerebrum/commit/a790290e0cf0aaf687f00c16784b7e250c2d7845))
* read-only vault mode (CEREBRUM_VAULT_READ_ONLY) ([#66](https://github.com/piurizza/cerebrum/issues/66)) ([7c29937](https://github.com/piurizza/cerebrum/commit/7c29937cdd06ae19ec66cc4d08b8cf52bc7a7e2c))


### Bug Fixes

* **auth:** tie access tokens and sign-in flows to their instance, require an expiry ([#79](https://github.com/piurizza/cerebrum/issues/79)) ([6bde6ac](https://github.com/piurizza/cerebrum/commit/6bde6ac8b3f4a56af87c4362f2d4c32163405dd5))
* **deps:** update vulnerable dependencies and scan lockfiles for advisories ([#74](https://github.com/piurizza/cerebrum/issues/74)) ([a02557d](https://github.com/piurizza/cerebrum/commit/a02557dfb1644db544897ea46d7b57c0aefb0aff))
* follow markdown links and images to names with spaces ([#77](https://github.com/piurizza/cerebrum/issues/77)) ([a4bf80f](https://github.com/piurizza/cerebrum/commit/a4bf80ffc5e4eda971cac5b2903c1d5512c542b2))
* keep a password admin, start a second read-only instance, reject hidden note folders ([#70](https://github.com/piurizza/cerebrum/issues/70)) ([37c8c45](https://github.com/piurizza/cerebrum/commit/37c8c45814bccb14b20f4b5c0b39b96894c97f2f))
* save the loaded note on Cmd+S pressed right after it opens ([#69](https://github.com/piurizza/cerebrum/issues/69)) ([e7b1078](https://github.com/piurizza/cerebrum/commit/e7b107880b5ec14ee878ed304bc037e27fc40749))
* settings a Docker .env couldn't set, LOG_LEVEL, and the upload limit ([#75](https://github.com/piurizza/cerebrum/issues/75)) ([1acf4f5](https://github.com/piurizza/cerebrum/commit/1acf4f524a3f3393531b5b0709e5ef0e23bc4f98))
* sign in with an identity provider behind Tailscale serve or a reverse proxy ([#78](https://github.com/piurizza/cerebrum/issues/78)) ([94905b8](https://github.com/piurizza/cerebrum/commit/94905b87538e4b842d752a620fef64cff0afe9ab))

## [0.4.0](https://github.com/piurizza/cerebrum/compare/v0.3.0...v0.4.0) (2026-10-21)


### Features

* understand [[wikilinks]] and optionally write them ([#61](https://github.com/piurizza/cerebrum/issues/61)) ([54a8015](https://github.com/piurizza/cerebrum/commit/54a80154d3dd70cbd1654fb13f665ec3b986f6f0))


### Bug Fixes

* label the rename form's final button Confirm ([#62](https://github.com/piurizza/cerebrum/issues/62)) ([95fc893](https://github.com/piurizza/cerebrum/commit/95fc893550ba33ecbdfec0a91c62d160c139f96d))

## [0.3.0](https://github.com/piurizza/cerebrum/compare/v0.2.0...v0.3.0) (2026-10-16)


### Upgrading from 0.2

Two defaults changed. Check `.env` before running `docker compose up -d`:

* **The ports moved from 8080/8443 to 7811/7812.** To keep your old address, set `CEREBRUM_PORT=8080` and `CEREBRUM_HTTPS_PORT=8443`. If you installed Cerebrum on a phone, keep the old HTTPS port: the installed app and its offline copy belong to that exact address, port included.
* **The ports now listen on this machine only.** If you open Cerebrum from other devices, set `CEREBRUM_BIND_ADDRESS=0.0.0.0`.

New installs with the one-command installer aren't affected.


### Features

* **desktop:** connect to a server on the same computer without asking ([#57](https://github.com/piurizza/cerebrum/issues/57)) ([4fd5628](https://github.com/piurizza/cerebrum/commit/4fd5628fba2635b0da9668bf5b2c25214491e1c8))
* install Cerebrum with one command, no clone, on x86_64 and arm64 ([#56](https://github.com/piurizza/cerebrum/issues/56)) ([56a2a34](https://github.com/piurizza/cerebrum/commit/56a2a346059cd83cbb18f8558ebbb2615ad9b8f3))
* use 7811/7812 as the default ports instead of 8080/8443 ([#55](https://github.com/piurizza/cerebrum/issues/55)) ([337f9cc](https://github.com/piurizza/cerebrum/commit/337f9ccb424e876af862f61aa72ab09f373368e8))

## [0.2.0](https://github.com/piurizza/cerebrum/compare/v0.1.0...v0.2.0) (2026-10-16)


### Features

* **desktop:** release a universal macOS .dmg ([#51](https://github.com/piurizza/cerebrum/issues/51)) ([91ec45d](https://github.com/piurizza/cerebrum/commit/91ec45d2e414f2265fd6c2ba460e98605bcea84c))
* **desktop:** Windows installer, with a CI smoke test that installs and launches it ([#54](https://github.com/piurizza/cerebrum/issues/54)) ([2477dcb](https://github.com/piurizza/cerebrum/commit/2477dcbc29c94c3bb12d00c000cb8c2ff25a2567))

## 0.1.0 (2026-10-16)


### Features

* add a delete action for notes ([#10](https://github.com/piurizza/cerebrum/issues/10)) ([7c32ce2](https://github.com/piurizza/cerebrum/commit/7c32ce2cc675ad7742bd5f9488119e57948a81f9))
* add cross-vault task view ([#31](https://github.com/piurizza/cerebrum/issues/31)) ([c5e5420](https://github.com/piurizza/cerebrum/commit/c5e54204ad065061b89a048282eaff7852deaf1c))
* add note templates to the "+ New note" flow ([#30](https://github.com/piurizza/cerebrum/issues/30)) ([f7ce6ca](https://github.com/piurizza/cerebrum/commit/f7ce6ca695eda7ac565798191bf42a4cba35b3d9))
* add one-click "today's note" entry point ([#29](https://github.com/piurizza/cerebrum/issues/29)) ([2a35d71](https://github.com/piurizza/cerebrum/commit/2a35d710b88237182d27a7c85fde728a782211c4))
* **auth:** backend authentication -- accounts, sessions, personal API tokens, admin capabilities ([#17](https://github.com/piurizza/cerebrum/issues/17)) ([996f2a1](https://github.com/piurizza/cerebrum/commit/996f2a12bdefdf0f4c7cbccc19ffbac8d84f1fad))
* **backend:** add OpenAPI schema export script ([fca2842](https://github.com/piurizza/cerebrum/commit/fca2842eab1b338518f7b2aaba83c1c3bbeca9d1))
* change your password from Settings ([3bffa11](https://github.com/piurizza/cerebrum/commit/3bffa1146fb53bdb1e5f77685b47641f5d7e6711))
* create a new note from the UI ([2987a6f](https://github.com/piurizza/cerebrum/commit/2987a6f1bd59431e0f824059c9f5f1a3863d1039))
* **deploy:** serve HTTPS with a self-signed cert (U1) ([ebb8d65](https://github.com/piurizza/cerebrum/commit/ebb8d657e197a7a80002b3c1ceab882c909450be))
* **desktop:** add native Linux desktop client ([#33](https://github.com/piurizza/cerebrum/issues/33)) ([d02b499](https://github.com/piurizza/cerebrum/commit/d02b499cf315cf8340f8e262f5912aa3bd74c181))
* **desktop:** auto-connect to a configured default server on first launch ([e1b7fa9](https://github.com/piurizza/cerebrum/commit/e1b7fa9ca0d056f08b2741fb8e83a4d7b2b4a1b7))
* **desktop:** navigate through on failure for previously-connected URLs (U5) ([114b7f9](https://github.com/piurizza/cerebrum/commit/114b7f9ebf0285e415c96f49a8a107a87a8bfc95))
* filter notes by tag in the sidebar ([#13](https://github.com/piurizza/cerebrum/issues/13)) ([1f95467](https://github.com/piurizza/cerebrum/commit/1f95467039ade00003695afacb72637bb1d71fd3))
* **frontend:** broaden mount cache-restore + optimistic seed + logout tombstone (U4) ([eff73c6](https://github.com/piurizza/cerebrum/commit/eff73c65cd5b86976e96f9d6202109c19cfec2f7))
* **frontend:** classify refresh 401/403, and GET-scope the 5xx offline signal (U2) ([68b1d59](https://github.com/piurizza/cerebrum/commit/68b1d5959ff1888183ae756856c24ca0e3d628ea))
* **frontend:** defense-in-depth offline guards on NoteBrowser create flow (U5) ([84d8e77](https://github.com/piurizza/cerebrum/commit/84d8e774e692f2260ee21d23c494e3e18b7791e8))
* **frontend:** full-screen modals + 44px touch targets on mobile (U3) ([c2523e4](https://github.com/piurizza/cerebrum/commit/c2523e4690c0bcac00aa1e45f1dbf21e872282d5))
* **frontend:** generate TypeScript types from the backend OpenAPI schema ([5bd6782](https://github.com/piurizza/cerebrum/commit/5bd678238dbf4fea680038529e6699ba002fe7d0))
* **frontend:** installable PWA (Phase 2 — U5-U12) ([16cf23a](https://github.com/piurizza/cerebrum/commit/16cf23aaa46594253ce9716326cccbd96c5ece70))
* **frontend:** iOS + theme-color meta; dynamic theme-color (U7) ([6655389](https://github.com/piurizza/cerebrum/commit/66553890bb4feeb34591ea471ca84878157abf1f))
* **frontend:** iOS Add-to-Home-Screen hint (U10) ([70ce249](https://github.com/piurizza/cerebrum/commit/70ce249d5cef738460893b777522c9c77d909cdd))
* **frontend:** mobile top bar + off-canvas drawer (U2) ([3c8c4ed](https://github.com/piurizza/cerebrum/commit/3c8c4ed4601b81733a434b7f1617d31f1a7a5eac))
* **frontend:** mobile viewport meta, 100dvh, breakpoint scaffold (U1) ([b5d86b0](https://github.com/piurizza/cerebrum/commit/b5d86b0adcc5a09ccbc3252fb805b82ca946a2a4))
* **frontend:** mobile-responsive layout (Phase 1 — U1-U4) ([d2e4437](https://github.com/piurizza/cerebrum/commit/d2e443775f81902804687cb2864a063011a6fb15))
* **frontend:** note editor + graph at phone width (U4) ([5ec0cd2](https://github.com/piurizza/cerebrum/commit/5ec0cd2ffa797eca5c8665a9e1b5463ba8e82cf8))
* **frontend:** offline context, read-only enforcement, auth restore (U4) ([cc09f50](https://github.com/piurizza/cerebrum/commit/cc09f508b7a7d946490e3fa4186c4a385712b88b))
* **frontend:** precache the app shell with a service worker (U2) ([fa8fb4d](https://github.com/piurizza/cerebrum/commit/fa8fb4d67a890df5ca6c188e90c244efb04d80db))
* **frontend:** proactive full-vault sync + API runtime caching (U3) ([9215be5](https://github.com/piurizza/cerebrum/commit/9215be53e8446e0e52fe5be8906a9c4795d19206))
* **frontend:** PWA icon assets (U5) ([a8925c6](https://github.com/piurizza/cerebrum/commit/a8925c63ae8d3a8998d8f31352a76c0dc6374723))
* **frontend:** PWA manifest + prompt-mode SW config (U6) ([6c803f5](https://github.com/piurizza/cerebrum/commit/6c803f599788eab4c4334b30eb5d796797d21f1d))
* **frontend:** refresh the note list when the window regains focus ([b0dab0e](https://github.com/piurizza/cerebrum/commit/b0dab0e0455e7783d9d153fb4cef9285364fac4d))
* **frontend:** render mermaid code blocks as diagrams in the preview ([90d1164](https://github.com/piurizza/cerebrum/commit/90d11649461e578d42ec2a08de74f0d3fe051647))
* **frontend:** serve cache on a 5xx and mark cache-served responses (U1) ([2e7e173](https://github.com/piurizza/cerebrum/commit/2e7e173c30274dc9f84974d4a2cd4c828fd22978))
* **frontend:** session-established marker + one-shot logout tombstone (U3) ([2338b04](https://github.com/piurizza/cerebrum/commit/2338b049f2c9ee427ed106898de525d2c600e368))
* **frontend:** standalone detection + Android install control (U9) ([8f2726a](https://github.com/piurizza/cerebrum/commit/8f2726aecc3a05f8acebdbe4633d2afdaac2fae7))
* **frontend:** SW reload prompt; move registration to RootLayout (U8) ([633a9b4](https://github.com/piurizza/cerebrum/commit/633a9b4c3d9591eb370fd947c0f93985e2a8821b))
* full-text search notes by content ([#12](https://github.com/piurizza/cerebrum/issues/12)) ([d0715eb](https://github.com/piurizza/cerebrum/commit/d0715eba1dc0d1f4cdb694f2e39ed64bc563e172))
* generate frontend API types from the backend's OpenAPI schema ([4b821a4](https://github.com/piurizza/cerebrum/commit/4b821a4512305d7229706bf936634fde68d1d078))
* **index:** add PendingRenameCache primitive (U2) ([c1aa6f0](https://github.com/piurizza/cerebrum/commit/c1aa6f02dbaefe5a9334c0b348c06f437f091535))
* **index:** make the backstop rescan cross-window-rename-aware (U4) ([273eb9c](https://github.com/piurizza/cerebrum/commit/273eb9ced5653f0e443c2037f8971e5ba0600672))
* insert a link to another note via [[ autocomplete while writing ([#14](https://github.com/piurizza/cerebrum/issues/14)) ([e75ddbe](https://github.com/piurizza/cerebrum/commit/e75ddbe70b3e9587b654bc096dffbe6edaf93a08))
* let the rename action update a note's title, not just its path ([#8](https://github.com/piurizza/cerebrum/issues/8)) ([f7f5200](https://github.com/piurizza/cerebrum/commit/f7f5200fbac54b4cc46fac2edd51fa49996f507d))
* link-aware note rename + collapsible folder tree ([#7](https://github.com/piurizza/cerebrum/issues/7)) ([3452386](https://github.com/piurizza/cerebrum/commit/3452386c779383a79eb57caa7ae20e4929e86e45))
* markdown preview mode for the note editor ([312b6d1](https://github.com/piurizza/cerebrum/commit/312b6d1eb7287495e64c797f3a47da5316ef2b42))
* MCP server for remote LLM access to the vault ([#16](https://github.com/piurizza/cerebrum/issues/16)) ([e1d4f10](https://github.com/piurizza/cerebrum/commit/e1d4f10165eb7966b3e6a6ec420d48733124276b))
* **mcp:** append-to-note, edit-note and delete-note tools ([8298ac2](https://github.com/piurizza/cerebrum/commit/8298ac27fc9488cd619e15a846a15fe115afa045))
* offline session continuity -- don't strand a cached vault at the login page ([4d1bab1](https://github.com/piurizza/cerebrum/commit/4d1bab17ce6d04fc82d97e6be3408e0d1500fee5))
* paste-to-embed image attachments ([#19](https://github.com/piurizza/cerebrum/issues/19)) ([b31aab4](https://github.com/piurizza/cerebrum/commit/b31aab4c37800d7bcba2b1a4e8654a8ecd6eb30c))
* pick a note's location from a folder-tree modal instead of typing a path ([#9](https://github.com/piurizza/cerebrum/issues/9)) ([260dfd1](https://github.com/piurizza/cerebrum/commit/260dfd1fbbe11ccb78150c20f13e64ff21986ae7))
* publish prebuilt images and Linux desktop packages with each release ([610e0c8](https://github.com/piurizza/cerebrum/commit/610e0c8368ac0d043dcdf703a6213569de9ec2d6))
* read the daily-notes and templates folders from the server ([6bf8a4e](https://github.com/piurizza/cerebrum/commit/6bf8a4efdb1e8b12a1a69e66454d018d4ba04038))
* redesign app icon and favicon ([f19caae](https://github.com/piurizza/cerebrum/commit/f19caaea9ca81afae72b8f6e9ab6e03607c08ebe))
* save a note via Cmd/Ctrl+S ([#15](https://github.com/piurizza/cerebrum/issues/15)) ([17e0620](https://github.com/piurizza/cerebrum/commit/17e0620117b775f89e1a24fffe2a36a6db188441))
* scaffold Cerebrum (self-hosted markdown second brain) ([a4f9f13](https://github.com/piurizza/cerebrum/commit/a4f9f1315c9fd2bf94bb1474ec7d8d3a4c257c47))
* show a note's created/updated timestamps in the UI ([#11](https://github.com/piurizza/cerebrum/issues/11)) ([d4a7d2a](https://github.com/piurizza/cerebrum/commit/d4a7d2a8907953a9492de1ecf1f8136301936a1a))
* show the note's path above the editor, with a copy button ([2d4f96b](https://github.com/piurizza/cerebrum/commit/2d4f96b87f221fb762d3d6b86995f7338ecbabcd))
* show the vault offline when the server is unreachable ([6067b17](https://github.com/piurizza/cerebrum/commit/6067b17ccb21cf92f886f46f5688f96f92982b47))
* **watcher:** index out-of-band .md edits without a restart ([#18](https://github.com/piurizza/cerebrum/issues/18)) ([f89decd](https://github.com/piurizza/cerebrum/commit/f89decddb46328288ef8fbb76d8c22ddbf28d3f6))
* **watcher:** pair renames whose delete/create span separate batches (U3) ([9424f17](https://github.com/piurizza/cerebrum/commit/9424f171eae3a64fd258a6168720e38cd936fbd1))
* **watcher:** preserve links across single-step external renames ([#21](https://github.com/piurizza/cerebrum/issues/21)) ([664b751](https://github.com/piurizza/cerebrum/commit/664b751764193cdc6bb1a530300806b2780effd3))


### Bug Fixes

* close cross-window rename pairing and attachment-relocation gaps ([6511bfc](https://github.com/piurizza/cerebrum/commit/6511bfc680428879ee2dce0f4b2c210b766297d7))
* dark-mode text invisibility + general UI/UX pass ([3565c6f](https://github.com/piurizza/cerebrum/commit/3565c6f60c0edecd866c2b619217584ef4acd1ce))
* disambiguate notes with duplicate titles in the sidebar list ([dc252c4](https://github.com/piurizza/cerebrum/commit/dc252c49cd507d31f9b8a9b8db00a03e56675a5b))
* **frontend:** actually populate the offline vault cache after login ([c319b62](https://github.com/piurizza/cerebrum/commit/c319b62647fa5f695f599745368a32ae3f0cbb1b))
* **frontend:** keep preview images and long links inside the reading column ([bbd01c9](https://github.com/piurizza/cerebrum/commit/bbd01c983791d0b38310bd906bcee56e3e1b5598))
* **frontend:** two bugs found only by real end-to-end offline testing ([41be46f](https://github.com/piurizza/cerebrum/commit/41be46ff6fea6b9ada51b0bf50d914443f88feb5))
* **index:** close a real race and a missing prune/invalidate in the shared rename cache ([1a2bb84](https://github.com/piurizza/cerebrum/commit/1a2bb840294fde960f5d0184224f0410b02a4b93))
* **notes:** close file-write race conditions with per-path locking ([#22](https://github.com/piurizza/cerebrum/issues/22)) ([84e3cdb](https://github.com/piurizza/cerebrum/commit/84e3cdb28231316f1f446b4a6bf48429f31ea44c))
* **notes:** relocate attachment folder on retarget_note_links (U1) ([f73a5b6](https://github.com/piurizza/cerebrum/commit/f73a5b628ec674daea1c15cddd2bd5a06f3ee199))
* **review:** close logout-race and offline-guard closure-staleness bugs ([436b07a](https://github.com/piurizza/cerebrum/commit/436b07adb3279637413d51ac19da2898037f5d29))
* **review:** close offline-mode read-only, auth-boundary, and reliability gaps ([d3d2324](https://github.com/piurizza/cerebrum/commit/d3d2324581c55acb5a911fb25cf86bd51415df4b))
* **review:** pin generated-type aliases against wrong schema-key mapping ([8c786e7](https://github.com/piurizza/cerebrum/commit/8c786e7d67ab4a8699e13c97b099d524aec8c331))
