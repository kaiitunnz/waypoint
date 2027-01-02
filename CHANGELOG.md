# Changelog

## [0.29.0](https://github.com/kaiitunnz/waypoint/compare/v0.28.0...v0.29.0) (2027-01-02)


### ⚠ BREAKING CHANGES

* support OpenCode v2 ([#627](https://github.com/kaiitunnz/waypoint/issues/627))

### Features

* adapt the v2 layout to input and width separately ([#618](https://github.com/kaiitunnz/waypoint/issues/618)) ([4a54e5e](https://github.com/kaiitunnz/waypoint/commit/4a54e5e21c0d26387f249211b5b6b78b4da28462))
* add a picture viewer and larger thumbnails in the message box ([#751](https://github.com/kaiitunnz/waypoint/issues/751)) ([68c9aef](https://github.com/kaiitunnz/waypoint/commit/68c9aefdb2bab5e4a63d742ba08641f7bbdd9ab3))
* add a v2 settings page with a conversation previews switch ([#628](https://github.com/kaiitunnz/waypoint/issues/628)) ([5f6e369](https://github.com/kaiitunnz/waypoint/commit/5f6e369c58034c3fe803483f71b8b75d02a29c41))
* add argument hints to the Waypoint skills ([#725](https://github.com/kaiitunnz/waypoint/issues/725)) ([43ad191](https://github.com/kaiitunnz/waypoint/commit/43ad1913fdef32f5dda42aa42aca3a69ff6a3863))
* add Claude Opus 5.6, Sonnet 5.6 and Haiku 5.5 to the model catalogue ([#733](https://github.com/kaiitunnz/waypoint/issues/733)) ([b0176a4](https://github.com/kaiitunnz/waypoint/commit/b0176a43f6944deab4fd531eff7ee723557b3da4))
* add the v2 assistant ([#757](https://github.com/kaiitunnz/waypoint/issues/757)) ([659f16b](https://github.com/kaiitunnz/waypoint/commit/659f16b5680d853da6a026188dd6dff65d9f1f70))
* add the v2 composer ([#624](https://github.com/kaiitunnz/waypoint/issues/624)) ([cdcd560](https://github.com/kaiitunnz/waypoint/commit/cdcd560b3034c0abe08cc91352dbaecc1fb01ee9))
* add the v2 design system and app shell ([#612](https://github.com/kaiitunnz/waypoint/issues/612)) ([d6ffd6e](https://github.com/kaiitunnz/waypoint/commit/d6ffd6e710b66f0c9ca8f9e9d82ab971634d73f8))
* add the v2 needs-you queue ([#634](https://github.com/kaiitunnz/waypoint/issues/634)) ([052c441](https://github.com/kaiitunnz/waypoint/commit/052c4415d30409ff17d7861e95862aaed0549893))
* add the v2 session inspector, sheet and settings ([#672](https://github.com/kaiitunnz/waypoint/issues/672)) ([a1cabf8](https://github.com/kaiitunnz/waypoint/commit/a1cabf8f357d020a7021d88dc0b8f2de3d4d7c65))
* add the v2 sessions home and switcher ([#613](https://github.com/kaiitunnz/waypoint/issues/613)) ([04c2610](https://github.com/kaiitunnz/waypoint/commit/04c2610658ccb6c3db11e3cabb07f175e88b47eb))
* add the v2 terminal view ([#630](https://github.com/kaiitunnz/waypoint/issues/630)) ([302a06a](https://github.com/kaiitunnz/waypoint/commit/302a06a6b933aabadf5e5ea66282895462b08288))
* add the v2 workspace explorer ([#696](https://github.com/kaiitunnz/waypoint/issues/696)) ([d688a77](https://github.com/kaiitunnz/waypoint/commit/d688a770922301c0b1393a845c51a890bdd8d2f6))
* add the waypoint-lead skill for long-running development ([#694](https://github.com/kaiitunnz/waypoint/issues/694)) ([1e6a01a](https://github.com/kaiitunnz/waypoint/commit/1e6a01a529aaff4889fec8e1ca63bbc4453f679f))
* add v2 approvals, questions and session docks ([#631](https://github.com/kaiitunnz/waypoint/issues/631)) ([b62e0b9](https://github.com/kaiitunnz/waypoint/commit/b62e0b9470812eb81a971b71b1be1c8c7784719f))
* answer Claude's model-switch prompts and keep the chosen model ([#740](https://github.com/kaiitunnz/waypoint/issues/740)) ([b27dece](https://github.com/kaiitunnz/waypoint/commit/b27dece8f9ce752f4470816a50783f87d56a4c9a))
* approve Claude terminal requests from anywhere ([#755](https://github.com/kaiitunnz/waypoint/issues/755)) ([fac020b](https://github.com/kaiitunnz/waypoint/commit/fac020b0e9a6525f9943b464d8f4e47d55275ea6))
* badge the v2 app icons as a preview ([#615](https://github.com/kaiitunnz/waypoint/issues/615)) ([1928fae](https://github.com/kaiitunnz/waypoint/commit/1928fae5ed6664ebb59110c9630f9ae93250c19e))
* choose what a forked session keeps ([#765](https://github.com/kaiitunnz/waypoint/issues/765)) ([9d717e5](https://github.com/kaiitunnz/waypoint/commit/9d717e5056e38782305b3c171aeea629bd3f85fd))
* clarify v2 session status and add rail session actions ([#644](https://github.com/kaiitunnz/waypoint/issues/644)) ([b3c3577](https://github.com/kaiitunnz/waypoint/commit/b3c357755675b08e4bf7f34be9338c79bf5edc93))
* expose pending asks across sessions ([#600](https://github.com/kaiitunnz/waypoint/issues/600)) ([d52d900](https://github.com/kaiitunnz/waypoint/commit/d52d900d2db5642cbf6deda06d50b87682aab43d))
* expose the frontend preview port through the Tailscale sidecar ([#611](https://github.com/kaiitunnz/waypoint/issues/611)) ([e3eb0ad](https://github.com/kaiitunnz/waypoint/commit/e3eb0ad325d7f68987f2802548b489e2c06a6691))
* find gitignored files in the workspace search ([#741](https://github.com/kaiitunnz/waypoint/issues/741)) ([cc21e64](https://github.com/kaiitunnz/waypoint/commit/cc21e64855a709cac73023b6cd96e92751273dda))
* focus the message box with / on the session page ([#776](https://github.com/kaiitunnz/waypoint/issues/776)) ([30e539e](https://github.com/kaiitunnz/waypoint/commit/30e539ec1ba227e4b8aa75ca4321652fbdd4edfb))
* free the space old history takes, and small v2 fixes ([#769](https://github.com/kaiitunnz/waypoint/issues/769)) ([fd32f1c](https://github.com/kaiitunnz/waypoint/commit/fd32f1cc85eb95a2249146aa0531bab35fbd6044))
* hide conversation previews in v2 session lists by default ([#641](https://github.com/kaiitunnz/waypoint/issues/641)) ([3302494](https://github.com/kaiitunnz/waypoint/commit/330249496f3a60f46754a88a36ed474e7ea009a5))
* launch sessions from v2 ([#632](https://github.com/kaiitunnz/waypoint/issues/632)) ([4830363](https://github.com/kaiitunnz/waypoint/commit/4830363be45f7955226746a0f5dd17e2c20202d2))
* let a lead force a context-watch compaction or park ([#707](https://github.com/kaiitunnz/waypoint/issues/707)) ([11cbce3](https://github.com/kaiitunnz/waypoint/commit/11cbce3867d64ed6920dbc132e722567a1a1fc85))
* let an account profile set its sessions' default usage source ([#743](https://github.com/kaiitunnz/waypoint/issues/743)) ([96389e8](https://github.com/kaiitunnz/waypoint/commit/96389e8d15fb070274656cf6f98ecfb72ae17e82))
* let any agent send files into the chat ([#752](https://github.com/kaiitunnz/waypoint/issues/752)) ([0178340](https://github.com/kaiitunnz/waypoint/commit/0178340d9041b98a8804382c06484858a61447e0))
* make the frontend bind host configurable ([#734](https://github.com/kaiitunnz/waypoint/issues/734)) ([eb5d2dc](https://github.com/kaiitunnz/waypoint/commit/eb5d2dc90d34120abd5c3c9b70adc05186b9fd3f))
* make worktrees on the server, in a folder you can set ([#773](https://github.com/kaiitunnz/waypoint/issues/773)) ([ca96fa0](https://github.com/kaiitunnz/waypoint/commit/ca96fa09c9bf6fb513dd6af460a763c8be17e6f3))
* open pictures and text files in place in the inbox and files ([#756](https://github.com/kaiitunnz/waypoint/issues/756)) ([4a45c2c](https://github.com/kaiitunnz/waypoint/commit/4a45c2c78183a70ad91b5178f0bebe609d4d7523))
* prepare updates before waypointctl restart stops anything ([#748](https://github.com/kaiitunnz/waypoint/issues/748)) ([d5224b0](https://github.com/kaiitunnz/waypoint/commit/d5224b081a26d4576752dccc736966470aaaadc6))
* refresh usage from the v2 Context and limits section ([#701](https://github.com/kaiitunnz/waypoint/issues/701)) ([2da68fb](https://github.com/kaiitunnz/waypoint/commit/2da68fbbd1cfdd86f4f3d517ec7ebde7a60946a2))
* remember several servers, each with its own sign-in ([#775](https://github.com/kaiitunnz/waypoint/issues/775)) ([a20ec4a](https://github.com/kaiitunnz/waypoint/commit/a20ec4ad50d77ad74af8784bbe6e75a85d0368bc))
* rename a session in place from the v2 session header ([#708](https://github.com/kaiitunnz/waypoint/issues/708)) ([a62e3ed](https://github.com/kaiitunnz/waypoint/commit/a62e3ed1058c71428b93f60ec6d391398586df41))
* render v2 session transcripts ([#614](https://github.com/kaiitunnz/waypoint/issues/614)) ([5248071](https://github.com/kaiitunnz/waypoint/commit/52480711153c730c32365a5a38a8ae9a93483200))
* run context watchers in the Waypoint backend ([#702](https://github.com/kaiitunnz/waypoint/issues/702)) ([a2082d4](https://github.com/kaiitunnz/waypoint/commit/a2082d46290f44a704356c65090ab98e3da5f665))
* run shell commands in sessions with ! ([#724](https://github.com/kaiitunnz/waypoint/issues/724)) ([81d78b4](https://github.com/kaiitunnz/waypoint/commit/81d78b429e0d7d84a0e53246946a5a6ab40f8117))
* select and preview a v2 frontend from an npm workspace ([#599](https://github.com/kaiitunnz/waypoint/issues/599)) ([6249a3a](https://github.com/kaiitunnz/waypoint/commit/6249a3aa09ec90df1ef21fce39906d26e4cdd839))
* send scheduled messages now and add the v2 scheduled sheet ([#633](https://github.com/kaiitunnz/waypoint/issues/633)) ([b1cd410](https://github.com/kaiitunnz/waypoint/commit/b1cd4100da3bb2b796cfd430cfa194dc3e6add79))
* show account usage on the v2 Usage page ([#709](https://github.com/kaiitunnz/waypoint/issues/709)) ([08a23d4](https://github.com/kaiitunnz/waypoint/commit/08a23d4c6e11f8156266163232dab6ca7cd8c85d))
* show and control a session's context watch in v2 ([#703](https://github.com/kaiitunnz/waypoint/issues/703)) ([c755eec](https://github.com/kaiitunnz/waypoint/commit/c755eece6b156836b87853106616f9c887336d5d))
* show OpenCode Go usage limits ([#727](https://github.com/kaiitunnz/waypoint/issues/727)) ([0c925c8](https://github.com/kaiitunnz/waypoint/commit/0c925c8bd1433f5605becfff8fc243f5e61534e8))
* show pictures in the chat as pictures ([#753](https://github.com/kaiitunnz/waypoint/issues/753)) ([451430b](https://github.com/kaiitunnz/waypoint/commit/451430b8119fa5c2293f2d91df83cfbaf08c1e1f))
* show the search syntax beside session search ([#754](https://github.com/kaiitunnz/waypoint/issues/754)) ([069be40](https://github.com/kaiitunnz/waypoint/commit/069be40f8e298e72e0f918364ea2dac1890f3d0c)), refs [#665](https://github.com/kaiitunnz/waypoint/issues/665)
* show tool-call descriptions and colour tool glyphs in v2 ([#663](https://github.com/kaiitunnz/waypoint/issues/663)) ([928e15b](https://github.com/kaiitunnz/waypoint/commit/928e15b7f9e33edf77d78148a7ce16b0a4ace27b))
* start a session from the v2 session screen ([#720](https://github.com/kaiitunnz/waypoint/issues/720)) ([bf0fd8c](https://github.com/kaiitunnz/waypoint/commit/bf0fd8c1753bf01bce04977e96f0eaa6ce5be5f1))
* start the backend with the scheduler held ([#674](https://github.com/kaiitunnz/waypoint/issues/674)) ([256ff61](https://github.com/kaiitunnz/waypoint/commit/256ff616a74b36755b7a7dadc17090a124ea18f4))
* support OpenCode v2 ([#627](https://github.com/kaiitunnz/waypoint/issues/627)) ([c46ebfa](https://github.com/kaiitunnz/waypoint/commit/c46ebfaecb2650f79c17b4866e9807d8f6f212fc))
* switch back to the chosen model without restarting Claude ([#745](https://github.com/kaiitunnz/waypoint/issues/745)) ([9032291](https://github.com/kaiitunnz/waypoint/commit/9032291e9f64ad8912f2f9dd5f841191f67ea524))
* tighten v2 session lists and fix switcher search ([#654](https://github.com/kaiitunnz/waypoint/issues/654)) ([adf4d0e](https://github.com/kaiitunnz/waypoint/commit/adf4d0e303f16f0cf4a10a48fe89070c256d552a))
* trim long v2 transcripts to save memory ([#710](https://github.com/kaiitunnz/waypoint/issues/710)) ([b9b6113](https://github.com/kaiitunnz/waypoint/commit/b9b61132ea27e60d5e255d8b64a69af8435064f3))


### Bug Fixes

* change a Claude session's status only at turn boundaries ([#660](https://github.com/kaiitunnz/waypoint/issues/660)) ([84f0826](https://github.com/kaiitunnz/waypoint/commit/84f082690420c92e199ea5ae6e30ee3b795c6ff0))
* check that a recorded pid is still waypointctl's process ([#742](https://github.com/kaiitunnz/waypoint/issues/742)) ([1bef60c](https://github.com/kaiitunnz/waypoint/commit/1bef60c21ca9208c7b0a15a7a5af48ef25b0dad9))
* close backend safety and stability gaps ([#758](https://github.com/kaiitunnz/waypoint/issues/758)) ([eb96118](https://github.com/kaiitunnz/waypoint/commit/eb961180b318f1e93070e19bc83d776925f94f6e))
* close the picture viewer with a click outside the picture ([#770](https://github.com/kaiitunnz/waypoint/issues/770)) ([ae67821](https://github.com/kaiitunnz/waypoint/commit/ae678216dacb47d1b72ff206e6df5464679179af))
* collapse command menu rows to name and hint ([#726](https://github.com/kaiitunnz/waypoint/issues/726)) ([3b67e3b](https://github.com/kaiitunnz/waypoint/commit/3b67e3bc20db33ff26548eb219cdd49c4d490928))
* confirm v2 dialogs with Enter ([#695](https://github.com/kaiitunnz/waypoint/issues/695)) ([f18b844](https://github.com/kaiitunnz/waypoint/commit/f18b844a7871de09a42f8a6ca971cc46c9957d52))
* draw system notes after a task card as dividers in v2 ([#679](https://github.com/kaiitunnz/waypoint/issues/679)) ([e81bf12](https://github.com/kaiitunnz/waypoint/commit/e81bf127d744bc5763a96b7e6a937a54ab29b862))
* fill the screen on touch in v2's full-screen layouts ([#655](https://github.com/kaiitunnz/waypoint/issues/655)) ([22524a7](https://github.com/kaiitunnz/waypoint/commit/22524a7c31c3dafef71543dad9750b503f0fea5c))
* fold long system notes in the v2 transcript ([#617](https://github.com/kaiitunnz/waypoint/issues/617)) ([3917441](https://github.com/kaiitunnz/waypoint/commit/3917441ed8d68387a41692a78370da42e326e6e1))
* keep a cut path's parts level in Safari ([#640](https://github.com/kaiitunnz/waypoint/issues/640)) ([3d40b85](https://github.com/kaiitunnz/waypoint/commit/3d40b85c59bbb82b4e8b596a173df68b11df221c))
* keep Claude sessions on their thread across account switches ([#706](https://github.com/kaiitunnz/waypoint/issues/706)) ([d807cf9](https://github.com/kaiitunnz/waypoint/commit/d807cf92e57e3b0cad4fdb5e05fbadd5d9f5c912))
* keep control characters in a message from acting as keys ([#777](https://github.com/kaiitunnz/waypoint/issues/777)) ([e148ccb](https://github.com/kaiitunnz/waypoint/commit/e148ccba2057353f7c6eddff0aaebd5dcd91e4ae))
* keep Load older next to the first message ([#629](https://github.com/kaiitunnz/waypoint/issues/629)) ([73cc2ea](https://github.com/kaiitunnz/waypoint/commit/73cc2ea81f40f35957705544dd81d65f59dc8d7f))
* keep one approval request while Claude's dialog counts down ([#774](https://github.com/kaiitunnz/waypoint/issues/774)) ([26f6a8e](https://github.com/kaiitunnz/waypoint/commit/26f6a8e7cf18aa8b4e1efb8c849d93e36b32fa31))
* keep tailing a claude_tty transcript after EnterWorktree moves it ([#638](https://github.com/kaiitunnz/waypoint/issues/638)) ([94e924e](https://github.com/kaiitunnz/waypoint/commit/94e924e2905480c7629145255ff91485060b27d4))
* keep the caret in its field above the iPhone keyboard in v2 ([#685](https://github.com/kaiitunnz/waypoint/issues/685)) ([ac8af62](https://github.com/kaiitunnz/waypoint/commit/ac8af6280fcfac4d447c16c43f362e78326bf966))
* keep the New session button out of the v2 session header ([#722](https://github.com/kaiitunnz/waypoint/issues/722)) ([51db40e](https://github.com/kaiitunnz/waypoint/commit/51db40ea59221076eeb18229fbf0727fc200a81f))
* keep the side pane open in the terminal view ([#771](https://github.com/kaiitunnz/waypoint/issues/771)) ([587e387](https://github.com/kaiitunnz/waypoint/commit/587e387f026b436a2fe07e7e17ecf0f14ca070a0))
* keep the v2 panel toggles in place as panels open and close ([#700](https://github.com/kaiitunnz/waypoint/issues/700)) ([66b5ea5](https://github.com/kaiitunnz/waypoint/commit/66b5ea5563aa0deef19b17a6325373853030548c))
* keep the v2 view switch in place when the view changes ([#651](https://github.com/kaiitunnz/waypoint/issues/651)) ([f75f73f](https://github.com/kaiitunnz/waypoint/commit/f75f73f40070775c57a3d26911c01c2e24d79f7e))
* keep v1 composer buttons clickable ([#625](https://github.com/kaiitunnz/waypoint/issues/625)) ([742408b](https://github.com/kaiitunnz/waypoint/commit/742408b87eb991bba0a98b7ca40bef0cfbe10c8d))
* keep v2 code copy buttons off the code and scrollbars off the text below ([#683](https://github.com/kaiitunnz/waypoint/issues/683)) ([d438a86](https://github.com/kaiitunnz/waypoint/commit/d438a86534c35543b4d75193b99d4e4fa5358cef))
* keep v2 Markdown table columns readable ([#717](https://github.com/kaiitunnz/waypoint/issues/717)) ([c751d28](https://github.com/kaiitunnz/waypoint/commit/c751d28a5c36fd7772300a80599ee19b5a5aa18f))
* keep v2 segmented controls steady when the selection moves ([#652](https://github.com/kaiitunnz/waypoint/issues/652)) ([e2691e1](https://github.com/kaiitunnz/waypoint/commit/e2691e125d6e4d48afbfd12ff184cdcf87debb95))
* keep v2 settings open after Apply and block Apply until they load ([#676](https://github.com/kaiitunnz/waypoint/issues/676)) ([8f62c3f](https://github.com/kaiitunnz/waypoint/commit/8f62c3f4924a990cdf353479dc26760ebbe5f505))
* keep v2 sheets above the touch keyboard and show path ends ([#667](https://github.com/kaiitunnz/waypoint/issues/667)) ([92224b4](https://github.com/kaiitunnz/waypoint/commit/92224b441878dd37a2cb49bd605bc9c2c34e97a3))
* let an agent load waypoint-lead when the human names it ([#723](https://github.com/kaiitunnz/waypoint/issues/723)) ([e56ab48](https://github.com/kaiitunnz/waypoint/commit/e56ab48705435f47afcd63f6be6ce0b312bc3b43))
* load the KaTeX stylesheet that matches the math renderer ([#698](https://github.com/kaiitunnz/waypoint/issues/698)) ([3998de0](https://github.com/kaiitunnz/waypoint/commit/3998de0ddf218f73f124a4fbdc1630e10588602b))
* mark a recommended answer by its label alone in v2 ([#648](https://github.com/kaiitunnz/waypoint/issues/648)) ([98e95fc](https://github.com/kaiitunnz/waypoint/commit/98e95fc03d435a5adf934fd5aabe71930cb86e31))
* mark failed OpenCode tool results as errors ([#616](https://github.com/kaiitunnz/waypoint/issues/616)) ([878c680](https://github.com/kaiitunnz/waypoint/commit/878c6801cbdabb51887eedcc2af3f4200053e540))
* name every v2 tool call and show a subagent's prompt ([#658](https://github.com/kaiitunnz/waypoint/issues/658)) ([5952682](https://github.com/kaiitunnz/waypoint/commit/5952682d206e78309a6131730df7dd69d1dcaaa0))
* name the call each claude_tty approval answers ([#647](https://github.com/kaiitunnz/waypoint/issues/647)) ([97ade3e](https://github.com/kaiitunnz/waypoint/commit/97ade3ebb78de88bd52393ecd4082d4585630b24))
* open v2 dock popovers at the strip's right edge ([#664](https://github.com/kaiitunnz/waypoint/issues/664)) ([799f0d5](https://github.com/kaiitunnz/waypoint/commit/799f0d5919666ccaf08f359b4cb6b09744ce91a7))
* polish the v2 transcript from the first UI audit ([#626](https://github.com/kaiitunnz/waypoint/issues/626)) ([b3d8c35](https://github.com/kaiitunnz/waypoint/commit/b3d8c3536ee63450c95bf3f51b57b366d8d89a5f))
* put Files before Changes in the v2 side pane ([#697](https://github.com/kaiitunnz/waypoint/issues/697)) ([790a448](https://github.com/kaiitunnz/waypoint/commit/790a4481d9dfb1bc0187b0825b493b58ec887aa6))
* read Claude Code 2.1.345 popups in claude_tty sessions ([#718](https://github.com/kaiitunnz/waypoint/issues/718)) ([7c0d2f4](https://github.com/kaiitunnz/waypoint/commit/7c0d2f4c90b6636b2a0f82809e5d6ae610337869))
* read light-theme hint text as an empty composer ([#732](https://github.com/kaiitunnz/waypoint/issues/732)) ([ecac7c9](https://github.com/kaiitunnz/waypoint/commit/ecac7c9f254abf88e621a9f34c31577856b18aad))
* run the Codex program that matches the SDK ([#766](https://github.com/kaiitunnz/waypoint/issues/766)) ([6e8a19e](https://github.com/kaiitunnz/waypoint/commit/6e8a19e7dc5e16709bc49db244fe3393cf0dfe14))
* show the real Lumid quota usage, with the Opus quota ([#721](https://github.com/kaiitunnz/waypoint/issues/721)) ([979d422](https://github.com/kaiitunnz/waypoint/commit/979d422be93d4e6055527db5f63d983cef3da633))
* show the start of folded command output in v2 ([#649](https://github.com/kaiitunnz/waypoint/issues/649)) ([850c199](https://github.com/kaiitunnz/waypoint/commit/850c1995e853beae7de9447780c7ed398cdc017a))
* show the whole question in v2's transcript question card ([#670](https://github.com/kaiitunnz/waypoint/issues/670)) ([ece539b](https://github.com/kaiitunnz/waypoint/commit/ece539b2971f7f61fdb62dfba91659e69611eb63))
* show v2 errors in dialogs and open one sheet at a time ([#772](https://github.com/kaiitunnz/waypoint/issues/772)) ([e7b6725](https://github.com/kaiitunnz/waypoint/commit/e7b6725e9f1f90c6490ed27077d4445308083037))
* size the v2 terminal font to the rest of the UI ([#650](https://github.com/kaiitunnz/waypoint/issues/650)) ([e98b422](https://github.com/kaiitunnz/waypoint/commit/e98b4221f3f84289d47c334e49ceb1931800f9b0))
* start the backend without waiting on any agent plugin ([#623](https://github.com/kaiitunnz/waypoint/issues/623)) ([6108932](https://github.com/kaiitunnz/waypoint/commit/6108932451610c30b17d9b540ecb707f39e939de))
* stop a recommended answer looking selected in v2 ([#642](https://github.com/kaiitunnz/waypoint/issues/642)) ([617e555](https://github.com/kaiitunnz/waypoint/commit/617e555b9c7c9386be25bbb6549d0d093a4c10ca))
* stop the local OpenCode server when the backend dies ([#686](https://github.com/kaiitunnz/waypoint/issues/686)) ([2112fcb](https://github.com/kaiitunnz/waypoint/commit/2112fcb65dbcee127f9ac8c32784be899fc16d66))
* submit long messages to claude_tty sessions ([#673](https://github.com/kaiitunnz/waypoint/issues/673)) ([2d18cf6](https://github.com/kaiitunnz/waypoint/commit/2d18cf6b165262003db7c3750025d45d48353f64))
* surface claude_tty multiple-choice questions ([#712](https://github.com/kaiitunnz/waypoint/issues/712)) ([8d25442](https://github.com/kaiitunnz/waypoint/commit/8d25442398e740802cc048c8fd9a85883016cff8))
* tidy the v2 session sheet's actions, Focus row and close button ([#680](https://github.com/kaiitunnz/waypoint/issues/680)) ([ba74fbf](https://github.com/kaiitunnz/waypoint/commit/ba74fbf261b845d42deca7c15d6d3903b034a531))
* treat a zombie process as stopped in waypointctl ([#735](https://github.com/kaiitunnz/waypoint/issues/735)) ([1f61208](https://github.com/kaiitunnz/waypoint/commit/1f61208c586216b0268f20eeb398e0a3e59608b9))


### Performance Improvements

* keep pictures out of transcript events ([#750](https://github.com/kaiitunnz/waypoint/issues/750)) ([d0cb91c](https://github.com/kaiitunnz/waypoint/commit/d0cb91ca3c63df2478b81d585782bc955fb91c98))
* keep session list and usage requests from blocking the backend ([#744](https://github.com/kaiitunnz/waypoint/issues/744)) ([987f5d9](https://github.com/kaiitunnz/waypoint/commit/987f5d97747963916d3b8548eb212027e3c69e2d))
* open Codex sessions faster ([#713](https://github.com/kaiitunnz/waypoint/issues/713)) ([7b3be60](https://github.com/kaiitunnz/waypoint/commit/7b3be60c4f295804eff599f270d3a79cd0f3e485))

## [0.28.0](https://github.com/kaiitunnz/waypoint/compare/v0.27.0...v0.28.0) (2026-11-24)


### Features

* add session lifecycle and held-message CLI commands ([#581](https://github.com/kaiitunnz/waypoint/issues/581)) ([0e2f124](https://github.com/kaiitunnz/waypoint/commit/0e2f124c6b12deb675ae7c8fb5489891c0b539dc))
* mark sessions awaiting an answer to their own question ([#582](https://github.com/kaiitunnz/waypoint/issues/582)) ([5179ff0](https://github.com/kaiitunnz/waypoint/commit/5179ff07a6cff9dc0b892e4929590ec0918a05e9))
* rank composer completions with fuzzy matching ([#569](https://github.com/kaiitunnz/waypoint/issues/569)) ([8ebede1](https://github.com/kaiitunnz/waypoint/commit/8ebede1fae437898ffe54c5736aea4fe36776bf9))


### Bug Fixes

* accept openai-codex 0.171.0 split thread items and bump the SDK ([#597](https://github.com/kaiitunnz/waypoint/issues/597)) ([3e8a3e6](https://github.com/kaiitunnz/waypoint/commit/3e8a3e6a6f3f7968b885751c17fbe416f10caf99))
* follow a composer /clear onto its new claude_tty conversation ([#580](https://github.com/kaiitunnz/waypoint/issues/580)) ([5b453f8](https://github.com/kaiitunnz/waypoint/commit/5b453f856ed0d4ddf5130efec47f7e343e4a8c0e))
* keep CLI help dumps working on typer 0.29 ([#598](https://github.com/kaiitunnz/waypoint/issues/598)) ([c47ee79](https://github.com/kaiitunnz/waypoint/commit/c47ee798d2e4aec4c1e3fa506bb648bcfe2d96b0))
* replace the in-process session CLI group with sessions attach-tmux ([#592](https://github.com/kaiitunnz/waypoint/issues/592)) ([67191b2](https://github.com/kaiitunnz/waypoint/commit/67191b25199bd955cd44fd197d9b9f208ec60208))
* settle resume status, refuse it on dialogs, accept new trust prompt ([#594](https://github.com/kaiitunnz/waypoint/issues/594)) ([2fd01bb](https://github.com/kaiitunnz/waypoint/commit/2fd01bb630130c64e071d9775a0564f862f3b0ee))
* stop cancel-and-wait from swallowing the caller's cancellation ([#596](https://github.com/kaiitunnz/waypoint/issues/596)) ([72ee944](https://github.com/kaiitunnz/waypoint/commit/72ee94488d6bb7a98d211bc38348935bba99bce3))
* stop tests and the Codex status probe from starting Codex daemons ([#593](https://github.com/kaiitunnz/waypoint/issues/593)) ([c26f5e7](https://github.com/kaiitunnz/waypoint/commit/c26f5e7cb49af74984d79788e98606dac8a133c7))

## [0.27.0](https://github.com/kaiitunnz/waypoint/compare/v0.26.2...v0.27.0) (2026-11-16)


### Features

* add Claude Fable 5.2 to the model catalogue ([#560](https://github.com/kaiitunnz/waypoint/issues/560)) ([414929a](https://github.com/kaiitunnz/waypoint/commit/414929a135eb335a48ac6e6349179657a09a61f3))
* add the waypoint-context skill ([#555](https://github.com/kaiitunnz/waypoint/issues/555)) ([fd245d4](https://github.com/kaiitunnz/waypoint/commit/fd245d4fc527b022b50ef6a4ba0642d3f5f81edd))
* attach files dropped anywhere on a session page ([#568](https://github.com/kaiitunnz/waypoint/issues/568)) ([7c5a141](https://github.com/kaiitunnz/waypoint/commit/7c5a1417c4905ea0cb93bfc0447b70ed1e0e61f1))


### Bug Fixes

* keep wide ordered-list markers inside chat bubbles ([#566](https://github.com/kaiitunnz/waypoint/issues/566)) ([f3d424c](https://github.com/kaiitunnz/waypoint/commit/f3d424c6c654782149eb760a24ca0a0dd70979e8))
* print one JSON document from ctx_watch status ([#559](https://github.com/kaiitunnz/waypoint/issues/559)) ([a6c05fc](https://github.com/kaiitunnz/waypoint/commit/a6c05fc61b590ef612a07a7988ea01e2f547891c))
* send the compaction pair at once on Claude Code ([#556](https://github.com/kaiitunnz/waypoint/issues/556)) ([771d44d](https://github.com/kaiitunnz/waypoint/commit/771d44d81781aaacd78eaa34b8b4722268165d87))


### Performance Improvements

* stream live sessions only and page exited history on demand ([#567](https://github.com/kaiitunnz/waypoint/issues/567)) ([090ef59](https://github.com/kaiitunnz/waypoint/commit/090ef59b23dc911a2434a64e17fb02769d5a5bbc))

## [0.26.2](https://github.com/kaiitunnz/waypoint/compare/v0.26.1...v0.26.2) (2026-11-04)


### Bug Fixes

* bind Codex approval decisions to request identity ([#541](https://github.com/kaiitunnz/waypoint/issues/541)) ([e35c6e2](https://github.com/kaiitunnz/waypoint/commit/e35c6e20d8f1a8b32a90b7acd7046c303d69360b))
* keep telemetry insight approvals internal and preserve replies ([#538](https://github.com/kaiitunnz/waypoint/issues/538)) ([25814ad](https://github.com/kaiitunnz/waypoint/commit/25814ad4b9d633cdf976e391c3cb26a8c1d4ad35))
* persist task dock dismissal across tabs and devices ([#546](https://github.com/kaiitunnz/waypoint/issues/546)) ([a8a8279](https://github.com/kaiitunnz/waypoint/commit/a8a8279a4b10a0ed01673db2b90a986831f1f53a))
* preserve OAuth usage percentages for Codex and Claude ([#525](https://github.com/kaiitunnz/waypoint/issues/525)) ([ef4a130](https://github.com/kaiitunnz/waypoint/commit/ef4a1309fbecd62d90e6a562a9fc3f76f4fec039))
* scope composer and schedule model lists to the account profile ([#545](https://github.com/kaiitunnz/waypoint/issues/545)) ([7da6abf](https://github.com/kaiitunnz/waypoint/commit/7da6abf358642fb6375297b1ec9a7a5e1e698898))

## [0.26.1](https://github.com/kaiitunnz/waypoint/compare/v0.26.0...v0.26.1) (2026-10-19)


### Bug Fixes

* prevent deleted telemetry snapshots from being restored ([#524](https://github.com/kaiitunnz/waypoint/issues/524)) ([67eaec9](https://github.com/kaiitunnz/waypoint/commit/67eaec912c45e2f5d1b3a29e7f78d96be801c7ce))
* read Codex usage credentials from auth.json on every probe ([#515](https://github.com/kaiitunnz/waypoint/issues/515)) ([9096ffc](https://github.com/kaiitunnz/waypoint/commit/9096ffc8522e849e9ce4d43387dd108d0a7c4214))
* show Claude TUI progress updates in claude_tty transcripts ([#522](https://github.com/kaiitunnz/waypoint/issues/522)) ([14831d3](https://github.com/kaiitunnz/waypoint/commit/14831d33b7194a630004e7b024dad6bb3adfd496))
* show the Codex compaction start in the Important view ([#503](https://github.com/kaiitunnz/waypoint/issues/503)) ([851cf1d](https://github.com/kaiitunnz/waypoint/commit/851cf1df5fb94d2aa4a21da0408f828178db6f9f))

## [0.26.0](https://github.com/kaiitunnz/waypoint/compare/v0.25.0...v0.26.0) (2026-10-03)


### Features

* add a pending-question dock and per-question cancellation ([#496](https://github.com/kaiitunnz/waypoint/issues/496)) ([d4c1625](https://github.com/kaiitunnz/waypoint/commit/d4c162529f9081230aa34c9ac472c7df29b115c5))
* answer Codex async questions and send steers without waiting ([#498](https://github.com/kaiitunnz/waypoint/issues/498)) ([e4884e0](https://github.com/kaiitunnz/waypoint/commit/e4884e05b82ef98ea6720bbaeed6e8579a53cd85))
* cover every Codex item and notification type ([#500](https://github.com/kaiitunnz/waypoint/issues/500)) ([7c61587](https://github.com/kaiitunnz/waypoint/commit/7c61587cc8e051a18b34911b07e3c35e4b1130ee))
* show Claude peer messages as task notifications and mark their turns ([#502](https://github.com/kaiitunnz/waypoint/issues/502)) ([54b0df6](https://github.com/kaiitunnz/waypoint/commit/54b0df6405ae51ccf385b8d34569cdcd1506ea4d))
* show Codex subagents as task cards with their reports ([#501](https://github.com/kaiitunnz/waypoint/issues/501)) ([ff4b7d2](https://github.com/kaiitunnz/waypoint/commit/ff4b7d2aae90e5d57fc1ccb6e3c92401a3d134d3))


### Bug Fixes

* keep Codex sessions running through retryable stream errors ([#499](https://github.com/kaiitunnz/waypoint/issues/499)) ([d477239](https://github.com/kaiitunnz/waypoint/commit/d4772398384e940657363dd361b23d15da68f044))

## [0.25.0](https://github.com/kaiitunnz/waypoint/compare/v0.24.2...v0.25.0) (2026-10-01)


### Features

* add Claude Sonnet 5.5 to the Claude Code model catalogue ([#485](https://github.com/kaiitunnz/waypoint/issues/485)) ([0a1d16a](https://github.com/kaiitunnz/waypoint/commit/0a1d16ad3ed894add8af9f02c8d5407600c3c302))


### Bug Fixes

* carry the usage limit source into /new, forks, subagents, and presets ([#495](https://github.com/kaiitunnz/waypoint/issues/495)) ([e744120](https://github.com/kaiitunnz/waypoint/commit/e744120242bdfb73ebdbbe861a5ed362de26192e))

## [0.24.2](https://github.com/kaiitunnz/waypoint/compare/v0.24.1...v0.24.2) (2026-09-25)


### Bug Fixes

* type Claude pane messages instead of pasting them ([#483](https://github.com/kaiitunnz/waypoint/issues/483)) ([359d442](https://github.com/kaiitunnz/waypoint/commit/359d4429cfb47e678a9db4efcfe18a44c6d61833))

## [0.24.1](https://github.com/kaiitunnz/waypoint/compare/v0.24.0...v0.24.1) (2026-09-25)


### Performance Improvements

* index the claude_tty open-question lookup ([059bec9](https://github.com/kaiitunnz/waypoint/commit/059bec96a4c646ec7a91824ad3846add1521a52a))

## [0.24.0](https://github.com/kaiitunnz/waypoint/compare/v0.23.0...v0.24.0) (2026-09-25)


### Features

* show Focus as a pill beside the connection status ([#478](https://github.com/kaiitunnz/waypoint/issues/478)) ([da05b71](https://github.com/kaiitunnz/waypoint/commit/da05b713c7c59cfdf5feaaccbf29b39dee9933b0))


### Bug Fixes

* link a task report only when its card can't show it whole ([#480](https://github.com/kaiitunnz/waypoint/issues/480)) ([0f8c2f9](https://github.com/kaiitunnz/waypoint/commit/0f8c2f9f20cea7f9faf465f20b95b53a031cc5ed))

## [0.23.0](https://github.com/kaiitunnz/waypoint/compare/v0.22.1...v0.23.0) (2026-09-24)


### Features

* add a warn-coded toggle to unlock emulated terminal pane input ([#474](https://github.com/kaiitunnz/waypoint/issues/474)) ([73cf0b3](https://github.com/kaiitunnz/waypoint/commit/73cf0b30327db6ac0b0f360edaedd24f305485fb))
* add Focus mode to hold agent, scheduled, and wake messages ([#475](https://github.com/kaiitunnz/waypoint/issues/475)) ([c6d795b](https://github.com/kaiitunnz/waypoint/commit/c6d795bb6ce62884f5f8a4c84e7df35b56f8dfd0))
* give SSH-target sessions workspace and skill discovery parity ([#472](https://github.com/kaiitunnz/waypoint/issues/472)) ([2553ba3](https://github.com/kaiitunnz/waypoint/commit/2553ba32dc893ffcf4a4731d699974e4b31736de))
* make the held-messages queue generic and hold owed wakes in it ([#477](https://github.com/kaiitunnz/waypoint/issues/477)) ([bb48c83](https://github.com/kaiitunnz/waypoint/commit/bb48c833c825d58b674fd84757509365b6f38c70))


### Bug Fixes

* keep claude_tty questions and plans respondable across async input ([#476](https://github.com/kaiitunnz/waypoint/issues/476)) ([4920e11](https://github.com/kaiitunnz/waypoint/commit/4920e11b89926bf7657550738c68575015ccae77))

## [0.22.1](https://github.com/kaiitunnz/waypoint/compare/v0.22.0...v0.22.1) (2026-09-23)


### Bug Fixes

* pin model, effort, and permission mode on claude_tty relaunch ([#465](https://github.com/kaiitunnz/waypoint/issues/465)) ([8c3debf](https://github.com/kaiitunnz/waypoint/commit/8c3debf66d0ae7e42e0b17ed83edfe711200b840))
* warn before a permission-mode change restarts a claude_tty session ([#467](https://github.com/kaiitunnz/waypoint/issues/467)) ([698ec6b](https://github.com/kaiitunnz/waypoint/commit/698ec6b14192197bc34b4058282c1f7a8b4acd5f))

## [0.22.0](https://github.com/kaiitunnz/waypoint/compare/v0.21.0...v0.22.0) (2026-09-22)


### Features

* add Claude Opus 5.5 to the Claude Code model catalogue ([#462](https://github.com/kaiitunnz/waypoint/issues/462)) ([00b901c](https://github.com/kaiitunnz/waypoint/commit/00b901ca3f8ef5f545f450e0cfad5025c72008dd))


### Bug Fixes

* lay out terminal-view notices above the key bar ([#464](https://github.com/kaiitunnz/waypoint/issues/464)) ([2f28f3b](https://github.com/kaiitunnz/waypoint/commit/2f28f3b65ad2eb9ed89ad5c045450fcb4a525edf))

## [0.21.0](https://github.com/kaiitunnz/waypoint/compare/v0.20.0...v0.21.0) (2026-09-20)


### Features

* batch consecutive task notifications in the transcript ([#461](https://github.com/kaiitunnz/waypoint/issues/461)) ([967bc50](https://github.com/kaiitunnz/waypoint/commit/967bc5005a7585973e097605ba1a3f713c96ec2b))
* preview captured task output and expand notification bodies ([#457](https://github.com/kaiitunnz/waypoint/issues/457)) ([0739d95](https://github.com/kaiitunnz/waypoint/commit/0739d95ea9fd6c9aca25222aada47ca648b84452))
* surface agent and tool activity in the transcript ([#460](https://github.com/kaiitunnz/waypoint/issues/460)) ([dc2a777](https://github.com/kaiitunnz/waypoint/commit/dc2a7778d27bbeda35d5fe4120f68ddcf08c9548))

## [0.20.0](https://github.com/kaiitunnz/waypoint/compare/v0.19.0...v0.20.0) (2026-09-19)


### Features

* surface Claude task notifications in the transcript ([#456](https://github.com/kaiitunnz/waypoint/issues/456)) ([e1cb300](https://github.com/kaiitunnz/waypoint/commit/e1cb300ae87ff1a7ba916090821820700748d2fd))
* surface the running model in claude_tty sessions ([#455](https://github.com/kaiitunnz/waypoint/issues/455)) ([826f7cd](https://github.com/kaiitunnz/waypoint/commit/826f7cd9adf1da094df44a07acbcb754c1d4a599))


### Bug Fixes

* keep local PATH out of remote account-scoped discovery env ([#453](https://github.com/kaiitunnz/waypoint/issues/453)) ([bd2c817](https://github.com/kaiitunnz/waypoint/commit/bd2c817485891b1857c2eb034db80735fc1a9627))

## [0.19.0](https://github.com/kaiitunnz/waypoint/compare/v0.18.0...v0.19.0) (2026-09-14)


### Features

* add agent-safe sessions settings CLI command ([#441](https://github.com/kaiitunnz/waypoint/issues/441)) ([0feec4f](https://github.com/kaiitunnz/waypoint/commit/0feec4f50ec0f91761e7a1c43e12ef64a22824d1))
* send a message at the next idle point ([#444](https://github.com/kaiitunnz/waypoint/issues/444)) ([d95cd04](https://github.com/kaiitunnz/waypoint/commit/d95cd0421249615aa4ea1dfcbc97df0823af8d0b))


### Bug Fixes

* auto-dismiss Claude auto-mode teaching popup in claude_tty ([#443](https://github.com/kaiitunnz/waypoint/issues/443)) ([e36626a](https://github.com/kaiitunnz/waypoint/commit/e36626a756c8bb632e51db054453833f1d48728e))
* retain manager spec writer until spec approval ([#442](https://github.com/kaiitunnz/waypoint/issues/442)) ([b851cfb](https://github.com/kaiitunnz/waypoint/commit/b851cfbab56aba91e3846793bdb8ada5b0a9a4cb))
* tolerate completed Codex sub-agent activity kind on restore ([#439](https://github.com/kaiitunnz/waypoint/issues/439)) ([4a1999e](https://github.com/kaiitunnz/waypoint/commit/4a1999e13298151cc9cc5c618494f62048c1d08f))

## [0.18.0](https://github.com/kaiitunnz/waypoint/compare/v0.17.0...v0.18.0) (2026-09-12)


### Features

* add Fable 5.1 to the Claude Code model catalogue ([#436](https://github.com/kaiitunnz/waypoint/issues/436)) ([9589008](https://github.com/kaiitunnz/waypoint/commit/9589008bced0d1530a9ff10b8622c69b191baef8))


### Bug Fixes

* allow switching a session back to no profile in settings ([#418](https://github.com/kaiitunnz/waypoint/issues/418)) ([62b4f25](https://github.com/kaiitunnz/waypoint/commit/62b4f2512f26eb813904ba3196efa573929261e7))
* warn before a model change restarts a claude_tty session ([#438](https://github.com/kaiitunnz/waypoint/issues/438)) ([37b2921](https://github.com/kaiitunnz/waypoint/commit/37b2921283120112249f96039b2dad286403782b))

## [0.17.0](https://github.com/kaiitunnz/waypoint/compare/v0.16.0...v0.17.0) (2026-08-28)


### Features

* add workspace path completion to session composers ([#417](https://github.com/kaiitunnz/waypoint/issues/417)) ([73a7e67](https://github.com/kaiitunnz/waypoint/commit/73a7e67e998fa09e0473529a00b7d76f010c27f9))
* render LaTeX math in all markdown surfaces ([#416](https://github.com/kaiitunnz/waypoint/issues/416)) ([2430cbb](https://github.com/kaiitunnz/waypoint/commit/2430cbb489d6d2ded6b9e117244ebf48b9990cae))
* surface Claude Code SendUserFile hand-offs in the session ([#409](https://github.com/kaiitunnz/waypoint/issues/409)) ([b5c97d7](https://github.com/kaiitunnz/waypoint/commit/b5c97d74cce8080e5ba410aa58db121570a16799))


### Bug Fixes

* keep markdown tables readable on mobile ([#407](https://github.com/kaiitunnz/waypoint/issues/407)) ([45d4585](https://github.com/kaiitunnz/waypoint/commit/45d45859683b0bdec9d98cd9d240442b108ad01d))

## [0.16.0](https://github.com/kaiitunnz/waypoint/compare/v0.15.2...v0.16.0) (2026-08-24)


### Features

* add optional context window for custom Claude models ([#401](https://github.com/kaiitunnz/waypoint/issues/401)) ([ad0e6c9](https://github.com/kaiitunnz/waypoint/commit/ad0e6c9091c9787a39aeda14923e75b8f77f6660))
* attach the spec to manager inbox review gates ([#405](https://github.com/kaiitunnz/waypoint/issues/405)) ([1035fcb](https://github.com/kaiitunnz/waypoint/commit/1035fcb6d172d8fb62b438e95de96945d2df64d3))
* lazy-load, filter, and sort the ticket board ([#406](https://github.com/kaiitunnz/waypoint/issues/406)) ([2e147a6](https://github.com/kaiitunnz/waypoint/commit/2e147a63688286fc0c6f6df6b30c47f103f04161))
* multi-column ticket board lanes for dense stages ([#404](https://github.com/kaiitunnz/waypoint/issues/404)) ([655a060](https://github.com/kaiitunnz/waypoint/commit/655a060573a554065e6d9607ad909496b2d73b75))


### Bug Fixes

* reap telemetry one-shot tmux sessions on teardown ([#386](https://github.com/kaiitunnz/waypoint/issues/386)) ([b002dbf](https://github.com/kaiitunnz/waypoint/commit/b002dbfc6015c05906af476d25d0cdb74d9c23a0))
* seed forked claude_tty transcript on creation ([#403](https://github.com/kaiitunnz/waypoint/issues/403)) ([25688db](https://github.com/kaiitunnz/waypoint/commit/25688db8622781329bd020a2cfd46114b2c8fe66))
* surface custom context window when a gateway reports only output tokens ([#402](https://github.com/kaiitunnz/waypoint/issues/402)) ([f9f5946](https://github.com/kaiitunnz/waypoint/commit/f9f59463278cbab0dd1886bb28bbb622f01ed0b8))

## [0.15.2](https://github.com/kaiitunnz/waypoint/compare/v0.15.1...v0.15.2) (2026-08-08)


### Bug Fixes

* preserve advanced launch settings when cloning /new sessions ([#385](https://github.com/kaiitunnz/waypoint/issues/385)) ([f29092b](https://github.com/kaiitunnz/waypoint/commit/f29092bcb1b452b14862964aaf267c7c6ab2a9cc))
* resolve Codex tool outcomes in telemetry ([#369](https://github.com/kaiitunnz/waypoint/issues/369)) ([0e7d7b8](https://github.com/kaiitunnz/waypoint/commit/0e7d7b89d409a44cccff992db1bc4c76ce3f8fa0))

## [0.15.1](https://github.com/kaiitunnz/waypoint/compare/v0.15.0...v0.15.1) (2026-07-27)


### Bug Fixes

* never label an AskUserQuestion answered without a recorded answer ([#368](https://github.com/kaiitunnz/waypoint/issues/368)) ([32ae801](https://github.com/kaiitunnz/waypoint/commit/32ae8019cbf7cf2e5acae0596df2c26dbd5713c6))
* publish Lumid rate-limit reset times ([#366](https://github.com/kaiitunnz/waypoint/issues/366)) ([25e5916](https://github.com/kaiitunnz/waypoint/commit/25e591690cb157d0071468cad3e8618a9e8f1cb8))

## [0.15.0](https://github.com/kaiitunnz/waypoint/compare/v0.14.0...v0.15.0) (2026-07-25)


### Features

* add Claude Opus 5 to the claude model catalogue (CLI 2.1.219 epoch) ([#360](https://github.com/kaiitunnz/waypoint/issues/360)) ([915c64e](https://github.com/kaiitunnz/waypoint/commit/915c64e721b21f8bac8195ac4eeeb6c40af70e2b))
* add per-session usage-provider selection ([#365](https://github.com/kaiitunnz/waypoint/issues/365)) ([69b97ca](https://github.com/kaiitunnz/waypoint/commit/69b97ca5c914e872cb84add81498519a35310631))


### Bug Fixes

* support switching to Claude profiles with static token auth ([#364](https://github.com/kaiitunnz/waypoint/issues/364)) ([d16f302](https://github.com/kaiitunnz/waypoint/commit/d16f302cd0cb6861f47f176774b97ec067ef09cf))

## [0.14.0](https://github.com/kaiitunnz/waypoint/compare/v0.13.0...v0.14.0) (2026-07-24)


### Features

* add configured Lumid usage provider (session-independent usage subsystem) ([#359](https://github.com/kaiitunnz/waypoint/issues/359)) ([f2f447d](https://github.com/kaiitunnz/waypoint/commit/f2f447d12ffb1e1336c5b186b5f1c25ecf623318))
* add custom model catalogue (extra_models) for the Claude agent ([#358](https://github.com/kaiitunnz/waypoint/issues/358)) ([1d1a480](https://github.com/kaiitunnz/waypoint/commit/1d1a480e672f41ff10d86e90bc2c4b5694e9d9a0))


### Bug Fixes

* detect claude_tty dialogs when queued messages render below the footer ([#355](https://github.com/kaiitunnz/waypoint/issues/355)) ([ab34ae4](https://github.com/kaiitunnz/waypoint/commit/ab34ae4fb83e7b71afa38edd62234ebe674c648b))
* recover claude_tty approval tool from the transcript when the dialog overflows the pane ([#357](https://github.com/kaiitunnz/waypoint/issues/357)) ([3760dbd](https://github.com/kaiitunnz/waypoint/commit/3760dbdc34a0178ded2c5510f283f656efd8f808))

## [0.13.0](https://github.com/kaiitunnz/waypoint/compare/v0.12.4...v0.13.0) (2026-07-20)


### Features

* add recurring (cron) schedules for sessions and messages ([#341](https://github.com/kaiitunnz/waypoint/issues/341)) ([daa857e](https://github.com/kaiitunnz/waypoint/commit/daa857ed45cfb620bd41893665e47a4b955e8895))
* add schedule, browse-workspace, and files actions to terminal popover ([#339](https://github.com/kaiitunnz/waypoint/issues/339)) ([b32362c](https://github.com/kaiitunnz/waypoint/commit/b32362c435baac708316578db3d7cddc0bcd881e))
* redesign the board page and streamline ticket posting ([#343](https://github.com/kaiitunnz/waypoint/issues/343)) ([b8f6f0b](https://github.com/kaiitunnz/waypoint/commit/b8f6f0bae8839af39219c7185d12beef3e9dfd6b))
* tighten the sessions panel — smaller cards, type, and actions ([#342](https://github.com/kaiitunnz/waypoint/issues/342)) ([838fcee](https://github.com/kaiitunnz/waypoint/commit/838fcee5d31d57c9b227b1cbb428bb6d11ef2896))


### Bug Fixes

* dismiss the claude_tty permission prompt reliably on interrupt ([#337](https://github.com/kaiitunnz/waypoint/issues/337)) ([6ba02d7](https://github.com/kaiitunnz/waypoint/commit/6ba02d761e1a4a2771d85b095087e171a45c7aa5))
* stop inbox sidebar rows from squishing instead of scrolling ([#340](https://github.com/kaiitunnz/waypoint/issues/340)) ([c10f75e](https://github.com/kaiitunnz/waypoint/commit/c10f75e63ba7e94241f4ce3aa15a700224edc793))

## [0.12.4](https://github.com/kaiitunnz/waypoint/compare/v0.12.3...v0.12.4) (2026-07-19)


### Bug Fixes

* add client-persisted toggle to show/hide exited sessions ([#335](https://github.com/kaiitunnz/waypoint/issues/335)) ([3e53edd](https://github.com/kaiitunnz/waypoint/commit/3e53eddb1b8f6a84638cacafad06a7ffbc669ba1))

## [0.12.3](https://github.com/kaiitunnz/waypoint/compare/v0.12.2...v0.12.3) (2026-07-18)


### Bug Fixes

* open the launch sheet preselected on preset click instead of launching ([#334](https://github.com/kaiitunnz/waypoint/issues/334)) ([b2a112a](https://github.com/kaiitunnz/waypoint/commit/b2a112a221d808e6df355778498cf492303e4b95))
* restore rate-limit reset time on the homepage telemetry tile ([#331](https://github.com/kaiitunnz/waypoint/issues/331)) ([46f6696](https://github.com/kaiitunnz/waypoint/commit/46f669655e9a0c7c3c5f4d1a8db21897c7c517f3))
* stop the launch sheet from stealing input focus on re-render ([#333](https://github.com/kaiitunnz/waypoint/issues/333)) ([d609ffb](https://github.com/kaiitunnz/waypoint/commit/d609ffb72142839a7ba00e60057d88f469307976))

## [0.12.2](https://github.com/kaiitunnz/waypoint/compare/v0.12.1...v0.12.2) (2026-07-18)


### Bug Fixes

* restore telemetry rate-limit refresh on the homepage tile ([#329](https://github.com/kaiitunnz/waypoint/issues/329)) ([ce85aa8](https://github.com/kaiitunnz/waypoint/commit/ce85aa8cac73a38c8cbab8b6e956eb90c403ce7d))

## [0.12.1](https://github.com/kaiitunnz/waypoint/compare/v0.12.0...v0.12.1) (2026-07-18)


### Bug Fixes

* match dedicated pages' width to the redesigned homepage ([#327](https://github.com/kaiitunnz/waypoint/issues/327)) ([bb829a3](https://github.com/kaiitunnz/waypoint/commit/bb829a36d1d10c935e046659bd914b22e0a53c0d))

## [0.12.0](https://github.com/kaiitunnz/waypoint/compare/v0.11.0...v0.12.0) (2026-07-18)


### Features

* sessions-first homepage control deck ([#325](https://github.com/kaiitunnz/waypoint/issues/325)) ([9a28a3a](https://github.com/kaiitunnz/waypoint/commit/9a28a3a2104c7fe4032e88eead3bfa5566ad49b8))

## [0.11.0](https://github.com/kaiitunnz/waypoint/compare/v0.10.1...v0.11.0) (2026-07-18)


### Features

* add opt-in Telegram notification center ([#322](https://github.com/kaiitunnz/waypoint/issues/322)) ([5f73046](https://github.com/kaiitunnz/waypoint/commit/5f7304622a7189f5eac4c74ad4cd1c187a6af508))
* per-signal notification config and active-session presence suppression ([#324](https://github.com/kaiitunnz/waypoint/issues/324)) ([875c9a3](https://github.com/kaiitunnz/waypoint/commit/875c9a3586f482dcbc86738fa45a3873daf1f694))

## [0.10.1](https://github.com/kaiitunnz/waypoint/compare/v0.10.0...v0.10.1) (2026-07-18)


### Features

* collapsible desktop board sidebar and off-app-bar view switch ([#321](https://github.com/kaiitunnz/waypoint/issues/321)) ([7172a29](https://github.com/kaiitunnz/waypoint/commit/7172a29f0b192b95de331bdb3a1f3678d87ce3b4))
* project-scope the Waypoint Manager backend for multiple managers ([#317](https://github.com/kaiitunnz/waypoint/issues/317)) ([06a9686](https://github.com/kaiitunnz/waypoint/commit/06a9686488188e03312f582508f96413fe642976))
* rework the board page into a mobile-first board workspace with manager mode ([#319](https://github.com/kaiitunnz/waypoint/issues/319)) ([6736e1d](https://github.com/kaiitunnz/waypoint/commit/6736e1ddc83a70e0ccc255fec5a4ac989501d91f))


### Bug Fixes

* order telemetry activity heatmap rows chronologically ([#320](https://github.com/kaiitunnz/waypoint/issues/320)) ([7f79e04](https://github.com/kaiitunnz/waypoint/commit/7f79e04fa83524bbab1f01fff7107d94cb68e8db))


### Miscellaneous Chores

* release 0.10.1 ([47db877](https://github.com/kaiitunnz/waypoint/commit/47db877182a765c217bfbdc706b147fbecf27961))

## [0.10.0](https://github.com/kaiitunnz/waypoint/compare/v0.9.3...v0.10.0) (2026-07-17)


### Features

* autonomous Waypoint Manager MVP — wake, state machine, skill ([#304](https://github.com/kaiitunnz/waypoint/issues/304)) ([6b6ee1b](https://github.com/kaiitunnz/waypoint/commit/6b6ee1b29f2646f5e08d3b7153ef1602c238ab98))

## [0.9.3](https://github.com/kaiitunnz/waypoint/compare/v0.9.2...v0.9.3) (2026-07-17)


### Features

* add a resizable desktop context-usage popover ([#311](https://github.com/kaiitunnz/waypoint/issues/311)) ([850a008](https://github.com/kaiitunnz/waypoint/commit/850a008426c34c9f414e0b6f32ee3ed89657aed1))
* break down the Database metric in telemetry instance health ([#315](https://github.com/kaiitunnz/waypoint/issues/315)) ([1ed879f](https://github.com/kaiitunnz/waypoint/commit/1ed879f4b00a2deb3294d3e4ff02880519ff91d4))


### Bug Fixes

* eliminate empty-insights refresh flash on the telemetry page ([#313](https://github.com/kaiitunnz/waypoint/issues/313)) ([2501038](https://github.com/kaiitunnz/waypoint/commit/250103808d6375d87f5e7a828c8bfa7f7c28cd8f))
* render the workspace dock as a full-screen sheet when it overflows the viewport ([#314](https://github.com/kaiitunnz/waypoint/issues/314)) ([78a0b9e](https://github.com/kaiitunnz/waypoint/commit/78a0b9e94e99b8b919e13f601b2ba34a46643085))


### Miscellaneous Chores

* release 0.9.3 ([d58fa01](https://github.com/kaiitunnz/waypoint/commit/d58fa01f8b94c061abe248c10c919156a3a5dd05))

## [0.9.2](https://github.com/kaiitunnz/waypoint/compare/v0.9.1...v0.9.2) (2026-07-12)


### Features

* add maintenance rebuild-telemetry command to re-run backfill ([#302](https://github.com/kaiitunnz/waypoint/issues/302)) ([14043e9](https://github.com/kaiitunnz/waypoint/commit/14043e95edad78dfeca352547ac7e15fecb91801))
* durable, observable NL-insight regeneration status ([#303](https://github.com/kaiitunnz/waypoint/issues/303)) ([44788a4](https://github.com/kaiitunnz/waypoint/commit/44788a4761655e7a12d9e3e002bab967f5165b5f))


### Bug Fixes

* add instance health and capacity telemetry ([#301](https://github.com/kaiitunnz/waypoint/issues/301)) ([b236e22](https://github.com/kaiitunnz/waypoint/commit/b236e2292513a5258419c08563d5de75c030be32))
* isolate /btw side-questions from built-in and MCP tools ([#298](https://github.com/kaiitunnz/waypoint/issues/298)) ([b661065](https://github.com/kaiitunnz/waypoint/commit/b661065c9a9ca361c4227719a69a10f1b15e4e0c))
* keep light terminal white slot light for ANSI themes ([#300](https://github.com/kaiitunnz/waypoint/issues/300)) ([fdd600c](https://github.com/kaiitunnz/waypoint/commit/fdd600cb11b7192dcb052fea54104ba3cab19931))


### Miscellaneous Chores

* release 0.9.2 ([7472cd3](https://github.com/kaiitunnz/waypoint/commit/7472cd3fc017b1562e8bb821b5a8d8916ad8c3fa))

## [0.9.1](https://github.com/kaiitunnz/waypoint/compare/v0.9.0...v0.9.1) (2026-07-12)


### Features

* make the usage telemetry dashboard opt-in ([#297](https://github.com/kaiitunnz/waypoint/issues/297)) ([eea18ba](https://github.com/kaiitunnz/waypoint/commit/eea18ba5b9a482c2bad7b7adb3842686334af2cc))


### Bug Fixes

* harden the AI usage telemetry dashboard against review findings ([#292](https://github.com/kaiitunnz/waypoint/issues/292)) ([cf5c37a](https://github.com/kaiitunnz/waypoint/commit/cf5c37a0ff80a08a0b2db5bc5b8f7a90ec70f3ef))
* resolve deferred telemetry review items (dead rollups, loop offload, edges) ([#294](https://github.com/kaiitunnz/waypoint/issues/294)) ([1757d9e](https://github.com/kaiitunnz/waypoint/commit/1757d9eaa9596620bdc3a023a9e5f9b46af72677))


### Performance Improvements

* speed up telemetry rollup recompute and dashboard aggregation ([#296](https://github.com/kaiitunnz/waypoint/issues/296)) ([1ac1ffa](https://github.com/kaiitunnz/waypoint/commit/1ac1ffaa250b81e8ac483c9ad81375c6147d9948))


### Miscellaneous Chores

* release 0.9.1 ([7a1c0d2](https://github.com/kaiitunnz/waypoint/commit/7a1c0d2d912154f7f306bd3bd57a329947430bee))

## [0.9.0](https://github.com/kaiitunnz/waypoint/compare/v0.8.2...v0.9.0) (2026-07-12)


### Features

* add opt-in natural-language telemetry insights ([#289](https://github.com/kaiitunnz/waypoint/issues/289)) ([bbe8e9e](https://github.com/kaiitunnz/waypoint/commit/bbe8e9e22b42053474d5cd4b2f072af61a8200a8))
* add the AI usage telemetry dashboard ([#288](https://github.com/kaiitunnz/waypoint/issues/288)) ([4c00f16](https://github.com/kaiitunnz/waypoint/commit/4c00f16369b4ce3c62b7b113b516453210028c91))

## [0.8.2](https://github.com/kaiitunnz/waypoint/compare/v0.8.1...v0.8.2) (2026-07-11)


### Bug Fixes

* preserve Claude context-window model provenance across resume ([#285](https://github.com/kaiitunnz/waypoint/issues/285)) ([5c14f22](https://github.com/kaiitunnz/waypoint/commit/5c14f228185b3e9eeeb406acf52a1046b4d9d1ad))
* suppress phantom "No response requested." turn after claude_tty resume ([#287](https://github.com/kaiitunnz/waypoint/issues/287)) ([20f4652](https://github.com/kaiitunnz/waypoint/commit/20f4652ec193cd0697c629e10406b9c8235f85e9))
* tolerate unknown Codex thread item types on session reattach ([#283](https://github.com/kaiitunnz/waypoint/issues/283)) ([f081580](https://github.com/kaiitunnz/waypoint/commit/f081580219b5a4bb2929bdc4d2089211b9434d6d))

## [0.8.1](https://github.com/kaiitunnz/waypoint/compare/v0.8.0...v0.8.1) (2026-07-11)


### Features

* sync the terminal surface to the Claude TUI theme ([#281](https://github.com/kaiitunnz/waypoint/issues/281)) ([710e354](https://github.com/kaiitunnz/waypoint/commit/710e35426288dfab61f7eccf238574f203eb3b1d))


### Miscellaneous Chores

* release 0.8.1 ([745570f](https://github.com/kaiitunnz/waypoint/commit/745570f84669abd66f6877c7982682ace27ac446))

## [0.8.0](https://github.com/kaiitunnz/waypoint/compare/v0.7.4...v0.8.0) (2026-07-10)


### Features

* switch a managed session's transport from Session settings ([#279](https://github.com/kaiitunnz/waypoint/issues/279)) ([9ff385b](https://github.com/kaiitunnz/waypoint/commit/9ff385bd7806080402402f0e03c2ca770b832f47))

## [0.7.4](https://github.com/kaiitunnz/waypoint/compare/v0.7.3...v0.7.4) (2026-07-10)


### Features

* add a full session settings editor ([#275](https://github.com/kaiitunnz/waypoint/issues/275)) ([bab940b](https://github.com/kaiitunnz/waypoint/commit/bab940b0eecb30f8cdc8a0c38e9eb8d1380d0f4d))
* recursively merge populated transcript stores on setup-transcripts ([#273](https://github.com/kaiitunnz/waypoint/issues/273)) ([09e85ae](https://github.com/kaiitunnz/waypoint/commit/09e85aee3de790bc61fb472bc2ac4f9ab8f9f012))
* separate session context window from cumulative token telemetry ([#277](https://github.com/kaiitunnz/waypoint/issues/277)) ([6e90c50](https://github.com/kaiitunnz/waypoint/commit/6e90c508b3c82e8463640add723082e2d16a1eef))
* tail remote claude_tty transcripts over the SSH seam ([#278](https://github.com/kaiitunnz/waypoint/issues/278)) ([6145677](https://github.com/kaiitunnz/waypoint/commit/6145677265e55ac668f94f999cb4b72eff8ea8bb))


### Bug Fixes

* order pin before settings on session cards and match hover style ([#276](https://github.com/kaiitunnz/waypoint/issues/276)) ([20d2397](https://github.com/kaiitunnz/waypoint/commit/20d2397d530a6fe9a119ae7de8957acd0c9fb2e4))


### Miscellaneous Chores

* release 0.7.4 ([c98350c](https://github.com/kaiitunnz/waypoint/commit/c98350caaaa3cfa6e65a2b09dbe925663cb036e5))

## [0.7.3](https://github.com/kaiitunnz/waypoint/compare/v0.7.2...v0.7.3) (2026-07-10)


### Features

* make assistant lifecycle profile-aware ([#270](https://github.com/kaiitunnz/waypoint/issues/270)) ([7982506](https://github.com/kaiitunnz/waypoint/commit/798250611e4d49231c50b7bb95f236998ca9d600))


### Bug Fixes

* restart unpersisted Codex threads on profile switch ([#272](https://github.com/kaiitunnz/waypoint/issues/272)) ([ae72604](https://github.com/kaiitunnz/waypoint/commit/ae7260494922a6a8acb6f11e2925f48497f195c0))


### Miscellaneous Chores

* release 0.7.3 ([7ec4be1](https://github.com/kaiitunnz/waypoint/commit/7ec4be1cf911972c93ed5b8475f23531460c2de1))

## [0.7.2](https://github.com/kaiitunnz/waypoint/compare/v0.7.1...v0.7.2) (2026-07-09)


### Features

* honor local_bin for local codex launches ([#268](https://github.com/kaiitunnz/waypoint/issues/268)) ([c933f00](https://github.com/kaiitunnz/waypoint/commit/c933f00ddd8121fede1452098f69b1d9b443766d))


### Miscellaneous Chores

* release 0.7.2 ([53226a2](https://github.com/kaiitunnz/waypoint/commit/53226a265c0e172dc4de124d520a94e087ba5772))

## [0.7.1](https://github.com/kaiitunnz/waypoint/compare/v0.7.0...v0.7.1) (2026-07-09)


### Features

* add compact session read output ([#267](https://github.com/kaiitunnz/waypoint/issues/267)) ([1d31e3a](https://github.com/kaiitunnz/waypoint/commit/1d31e3aee49bfd74fc62d1485ae225371209bdf5))
* add waypoint research skill ([#266](https://github.com/kaiitunnz/waypoint/issues/266)) ([42b0523](https://github.com/kaiitunnz/waypoint/commit/42b0523ec0e3b94fe42a07807090095f071ec4a8))
* switch account profiles on tmux-wrapped sessions ([#264](https://github.com/kaiitunnz/waypoint/issues/264)) ([2cfd9b3](https://github.com/kaiitunnz/waypoint/commit/2cfd9b34fe6faf4fa57409026ee6a5052e3b0eac))


### Miscellaneous Chores

* release 0.7.1 ([8e3362c](https://github.com/kaiitunnz/waypoint/commit/8e3362cbd6a4d417e2b1115434df740ab0426a3c))

## [0.7.0](https://github.com/kaiitunnz/waypoint/compare/v0.6.2...v0.7.0) (2026-07-09)


### Features

* account-profile selection and display in the web UI ([#242](https://github.com/kaiitunnz/waypoint/issues/242)) ([55e3645](https://github.com/kaiitunnz/waypoint/commit/55e3645185ce0523cc4695103feeaf270b486d1a))
* add account/config-dir profiles (config, capabilities, metadata) ([#231](https://github.com/kaiitunnz/waypoint/issues/231)) ([28a19b6](https://github.com/kaiitunnz/waypoint/commit/28a19b66297cafa6fb21e16ae2aacc71a5be8321))
* add account/config-profile switching to the CLI ([#238](https://github.com/kaiitunnz/waypoint/issues/238)) ([f891e34](https://github.com/kaiitunnz/waypoint/commit/f891e34e698348def63f4b9ec06fd38676958c47))
* add accounts probe/doctor/setup-transcripts CLI and endpoints ([#251](https://github.com/kaiitunnz/waypoint/issues/251)) ([35b5e6e](https://github.com/kaiitunnz/waypoint/commit/35b5e6e13470b5651e4436cc8b3a3ccd60af0c7d))
* add native transcript availability for profile switching ([#236](https://github.com/kaiitunnz/waypoint/issues/236)) ([49f7117](https://github.com/kaiitunnz/waypoint/commit/49f711744c9efb59e2cf1c9b7048295c39360f11))
* elevate account profile to session context in the web UI ([#260](https://github.com/kaiitunnz/waypoint/issues/260)) ([dd73734](https://github.com/kaiitunnz/waypoint/commit/dd737346dc9c48e90ea5429ebe49b8fdf8ca480d))
* extend account-profile switching to SSH remote launch targets ([#259](https://github.com/kaiitunnz/waypoint/issues/259)) ([2ba3ff5](https://github.com/kaiitunnz/waypoint/commit/2ba3ff501e0ec0b6319c8df2e630181542976534))
* live account/launch-settings switch via restart-and-resume ([#237](https://github.com/kaiitunnz/waypoint/issues/237)) ([2529995](https://github.com/kaiitunnz/waypoint/commit/2529995ff59f6884cba00cf431180de9119cffe6))
* persist and apply account-profile selection at launch ([#234](https://github.com/kaiitunnz/waypoint/issues/234)) ([15037d1](https://github.com/kaiitunnz/waypoint/commit/15037d11364f66d5aa2e4e934077758378a4c50a))
* persist verified-account provenance on sessions ([#263](https://github.com/kaiitunnz/waypoint/issues/263)) ([e8ef802](https://github.com/kaiitunnz/waypoint/commit/e8ef802ee29570ff89adb7e37f7ba84e1938ce3d))
* reject account profiles whose config dir isn't set up ([#250](https://github.com/kaiitunnz/waypoint/issues/250)) ([947190c](https://github.com/kaiitunnz/waypoint/commit/947190c5180b14ac7416b54fc77f9ddf4a56cc9d))
* scope discovery (models, threads, import, delete) to the account profile ([#261](https://github.com/kaiitunnz/waypoint/issues/261)) ([735d341](https://github.com/kaiitunnz/waypoint/commit/735d3416c67588413f5d32ba452122fbdfd03be9))
* switch a running session's account profile from the composer ([#243](https://github.com/kaiitunnz/waypoint/issues/243)) ([8630325](https://github.com/kaiitunnz/waypoint/commit/8630325ada7d54bea561555e8e0e78795b9af779))


### Bug Fixes

* add transcript response submit shortcuts ([#240](https://github.com/kaiitunnz/waypoint/issues/240)) ([73913ff](https://github.com/kaiitunnz/waypoint/commit/73913ff658389ba160a261cb006ae136cd600679))
* probe rate limits with the session's account env ([#235](https://github.com/kaiitunnz/waypoint/issues/235)) ([6e5492d](https://github.com/kaiitunnz/waypoint/commit/6e5492d2d42eeeb1c8202cef8292e2ae6c12f6ca))
* relaunch the pane when switching launch settings on claude_tty ([#239](https://github.com/kaiitunnz/waypoint/issues/239)) ([4d3ecda](https://github.com/kaiitunnz/waypoint/commit/4d3ecdafdab2eb65337b0b5bdb3642026c279d3a))
* resolve codex per-session ops against the profile CODEX_HOME ([#247](https://github.com/kaiitunnz/waypoint/issues/247)) ([5da8484](https://github.com/kaiitunnz/waypoint/commit/5da84846ceb8699fd4523cfa3c528430e1c9319e))
* resume the same thread across an account switch on pane transports ([#241](https://github.com/kaiitunnz/waypoint/issues/241)) ([2861ebf](https://github.com/kaiitunnz/waypoint/commit/2861ebfc83edea3134c4b03fb6b455eba8dce5b4))
* scope claude_code per-session ops to the profile config dir ([#248](https://github.com/kaiitunnz/waypoint/issues/248)) ([5d995e5](https://github.com/kaiitunnz/waypoint/commit/5d995e54b961f8a626fbab3d0bd9e313284e5db3))
* scope claude_tty plan-file detection to the profile config dir ([#249](https://github.com/kaiitunnz/waypoint/issues/249)) ([92d7f5f](https://github.com/kaiitunnz/waypoint/commit/92d7f5f1f83025527373be3b0acda1179abbbe06))
* tail the profile's config dir for claude_tty sessions ([#246](https://github.com/kaiitunnz/waypoint/issues/246)) ([45b5cd3](https://github.com/kaiitunnz/waypoint/commit/45b5cd37c2973531c7624533bbf8abf418a8ce6c))
* top-align session-context field row so controls share an edge ([#262](https://github.com/kaiitunnz/waypoint/issues/262)) ([4f4f708](https://github.com/kaiitunnz/waypoint/commit/4f4f7086b9fe6b7a0212307b487383299d4e4521))

## [0.6.2](https://github.com/kaiitunnz/waypoint/compare/v0.6.1...v0.6.2) (2026-07-06)


### Bug Fixes

* confirm preset deletion and stop preset save from launching a session ([#228](https://github.com/kaiitunnz/waypoint/issues/228)) ([6e61c43](https://github.com/kaiitunnz/waypoint/commit/6e61c438b079edcebe3f5130f791fa16bbec88dc))

## [0.6.1](https://github.com/kaiitunnz/waypoint/compare/v0.6.0...v0.6.1) (2026-07-06)


### Bug Fixes

* support session path copying ([#226](https://github.com/kaiitunnz/waypoint/issues/226)) ([d9c4017](https://github.com/kaiitunnz/waypoint/commit/d9c4017eeb19084e6a691968b31c46c78c49d452))

## [0.6.0](https://github.com/kaiitunnz/waypoint/compare/v0.5.1...v0.6.0) (2026-07-05)


### Features

* add session creation presets ([#224](https://github.com/kaiitunnz/waypoint/issues/224)) ([6886eff](https://github.com/kaiitunnz/waypoint/commit/6886eff24f97ca2a7f96facb2219920790175091))

## [0.5.1](https://github.com/kaiitunnz/waypoint/compare/v0.5.0...v0.5.1) (2026-07-05)


### Bug Fixes

* add launch environment variables ([#222](https://github.com/kaiitunnz/waypoint/issues/222)) ([5fb7677](https://github.com/kaiitunnz/waypoint/commit/5fb7677e825af019860c36a4efea374388dc2089))

## [0.5.0](https://github.com/kaiitunnz/waypoint/compare/v0.4.1...v0.5.0) (2026-07-04)


### Features

* add a user inbox for lead-initiated human checkpoints ([#218](https://github.com/kaiitunnz/waypoint/issues/218)) ([7cc9453](https://github.com/kaiitunnz/waypoint/commit/7cc945351fda4d081f64f366d1c801bd6a59df5a))
* add batch deletion to the inbox (select + delete-resolved) ([#220](https://github.com/kaiitunnz/waypoint/issues/220)) ([0521e8b](https://github.com/kaiitunnz/waypoint/commit/0521e8bce6b1e19696a2c99d9079e77b264e1c70))
* add board ready dep-satisfaction query ([#216](https://github.com/kaiitunnz/waypoint/issues/216)) ([455aee5](https://github.com/kaiitunnz/waypoint/commit/455aee51a4cb0568e3d2c68901ba536a7b950b70))
* add waypoint-crew skill for autonomous engineering orgs ([#210](https://github.com/kaiitunnz/waypoint/issues/210)) ([1780130](https://github.com/kaiitunnz/waypoint/commit/1780130a36c02f83bad2c4444066e0f1441e6b6d))
* patch board cell metadata with set-meta --merge ([#212](https://github.com/kaiitunnz/waypoint/issues/212)) ([132f93e](https://github.com/kaiitunnz/waypoint/commit/132f93e4795d996040f833a658f9e6fd5717288b))
* pin and manage session attachments from the CLI ([#213](https://github.com/kaiitunnz/waypoint/issues/213)) ([a49812a](https://github.com/kaiitunnz/waypoint/commit/a49812a94d086aaac473ae2f242b34e03f1f1902))
* recursive spawn-tree and idle filtering for sessions ([#215](https://github.com/kaiitunnz/waypoint/issues/215)) ([5e38c85](https://github.com/kaiitunnz/waypoint/commit/5e38c85cd4dfdd0d6c2c1241ac20d80cb061b488))
* scroll buttons and key-bar for desktop and the emulated pane ([#217](https://github.com/kaiitunnz/waypoint/issues/217)) ([4ccffc1](https://github.com/kaiitunnz/waypoint/commit/4ccffc163895b2af8db3792ed5c51ed0492a3e97))
* session tags and selective reap ([#214](https://github.com/kaiitunnz/waypoint/issues/214)) ([073d481](https://github.com/kaiitunnz/waypoint/commit/073d4810b80c68167e152bf93cbb27d43b1599b1))

## [0.4.1](https://github.com/kaiitunnz/waypoint/compare/v0.4.0...v0.4.1) (2026-07-02)


### Bug Fixes

* reject a nonexistent working directory at session launch ([#206](https://github.com/kaiitunnz/waypoint/issues/206)) ([5a05b10](https://github.com/kaiitunnz/waypoint/commit/5a05b106de666da883e2172158e7caa5688eae80))
* replay thread history into imported sessions ([#208](https://github.com/kaiitunnz/waypoint/issues/208)) ([c2fcc67](https://github.com/kaiitunnz/waypoint/commit/c2fcc674e238558c52e8725dd2b158d67d58a95e))
* unify row actions and dock expand behavior ([#209](https://github.com/kaiitunnz/waypoint/issues/209)) ([d69ab66](https://github.com/kaiitunnz/waypoint/commit/d69ab66219f77d6a47c6ea96cb926e07fe67e17c))

## [0.4.0](https://github.com/kaiitunnz/waypoint/compare/v0.3.0...v0.4.0) (2026-07-02)


### Features

* restyle the design system — flat instruments, liquid-glass chrome ([#203](https://github.com/kaiitunnz/waypoint/issues/203)) ([686cd13](https://github.com/kaiitunnz/waypoint/commit/686cd13bf6002c07937cfb4469a7618ec53d0d6d))


### Bug Fixes

* keep the task dock visible for out-of-window todos ([#205](https://github.com/kaiitunnz/waypoint/issues/205)) ([53ca3b8](https://github.com/kaiitunnz/waypoint/commit/53ca3b82801860c2667fe32ccef67e2571ad5bf1))

## [0.3.0](https://github.com/kaiitunnz/waypoint/compare/v0.2.0...v0.3.0) (2026-07-01)


### Features

* add /btw side-questions to the Claude agent ([#181](https://github.com/kaiitunnz/waypoint/issues/181)) ([1d266aa](https://github.com/kaiitunnz/waypoint/commit/1d266aaee600f57ed50e625c4ac85e7df8204a35))
* add `update --check` to report available updates without applying ([#185](https://github.com/kaiitunnz/waypoint/issues/185)) ([a18c964](https://github.com/kaiitunnz/waypoint/commit/a18c964eace0c0cd0f85b3d7fc49b9c32a30f2d0))
* add event coalescing to CLI sessions events and output ([#183](https://github.com/kaiitunnz/waypoint/issues/183)) ([6442852](https://github.com/kaiitunnz/waypoint/commit/6442852d395d0983fbd58457e297ac5ee3fe6ff6))
* add password SSH auth for remote coding sessions ([#189](https://github.com/kaiitunnz/waypoint/issues/189)) ([0f0dea9](https://github.com/kaiitunnz/waypoint/commit/0f0dea949c75082089a4b4b54cce3938d2d517a6))
* add scheduled messages for sessions ([#192](https://github.com/kaiitunnz/waypoint/issues/192)) ([091ef40](https://github.com/kaiitunnz/waypoint/commit/091ef4068529e0704357d6f03c50cf944c0c7ba1))
* delete resumable threads from the resume list ([#186](https://github.com/kaiitunnz/waypoint/issues/186)) ([c8ec6b7](https://github.com/kaiitunnz/waypoint/commit/c8ec6b7edce4e8e5643b9b3ed6c08c81be86a4c6))
* make the Claude model & effort catalogue CLI-version aware ([#191](https://github.com/kaiitunnz/waypoint/issues/191)) ([001a6e6](https://github.com/kaiitunnz/waypoint/commit/001a6e66ba4b7a66b5b86fb3cfe65c58e4d74ff7))
* polish the session list layout and add a top pager ([#194](https://github.com/kaiitunnz/waypoint/issues/194)) ([bc8840f](https://github.com/kaiitunnz/waypoint/commit/bc8840f51c8046d1473a1ba84fb9fb4e92177111))
* restyle session/schedule actions as chips and align scheduled rows ([#187](https://github.com/kaiitunnz/waypoint/issues/187)) ([cf337eb](https://github.com/kaiitunnz/waypoint/commit/cf337ebd74074e33b801a4b6c191e0ea9334fd19))
* support deleting resumable OpenCode threads ([#190](https://github.com/kaiitunnz/waypoint/issues/190)) ([715c741](https://github.com/kaiitunnz/waypoint/commit/715c741a3dd5f42f479a8ed8ff37698c88aa53f4))


### Bug Fixes

* keep wide tasks from overflowing the task dock past the viewport ([#188](https://github.com/kaiitunnz/waypoint/issues/188)) ([c6ce413](https://github.com/kaiitunnz/waypoint/commit/c6ce41391172252ea45e4ffb054510fb8bd40269))

## [0.2.0](https://github.com/kaiitunnz/waypoint/compare/v0.1.3...v0.2.0) (2026-06-26)


### Features

* add a branch chip, paginated tree, and file finder to the explorer ([#178](https://github.com/kaiitunnz/waypoint/issues/178)) ([da3681d](https://github.com/kaiitunnz/waypoint/commit/da3681d3620fd3fdef029e8169e4a2a1e2934e1f))
* add a copy button and syntax highlighting to transcript code blocks ([#175](https://github.com/kaiitunnz/waypoint/issues/175)) ([c8af340](https://github.com/kaiitunnz/waypoint/commit/c8af3402bac803b1229321d5a7502837ece58871))
* add a waypointd out-of-band remote-control console ([#179](https://github.com/kaiitunnz/waypoint/issues/179)) ([5a309d6](https://github.com/kaiitunnz/waypoint/commit/5a309d65260c1412218cca1fdb6278cdd3e96d35))
* add git status and a full-file diff viewer to the file explorer ([#177](https://github.com/kaiitunnz/waypoint/issues/177)) ([6b85d90](https://github.com/kaiitunnz/waypoint/commit/6b85d90e2f9bc22c63e0e343a8e84541d0b20306))


### Bug Fixes

* rework the control console for robust, concurrent ops ([#180](https://github.com/kaiitunnz/waypoint/issues/180)) ([c37e5d2](https://github.com/kaiitunnz/waypoint/commit/c37e5d22508f5dfd540efe116fb8ceb78af66672))

## [0.1.3](https://github.com/kaiitunnz/waypoint/compare/v0.1.2...v0.1.3) (2026-06-25)


### Bug Fixes

* reinstall waypointctl on update so the version isn't masked by uv's cache ([#173](https://github.com/kaiitunnz/waypoint/issues/173)) ([6d4b811](https://github.com/kaiitunnz/waypoint/commit/6d4b81164ba7755a9aa8b0e1dfd68036f9c42c35))

## [0.1.2](https://github.com/kaiitunnz/waypoint/compare/v0.1.1...v0.1.2) (2026-06-25)


### Bug Fixes

* add a clean uninstall path (waypointctl uninstall + uninstall.sh) ([#171](https://github.com/kaiitunnz/waypoint/issues/171)) ([2f7b851](https://github.com/kaiitunnz/waypoint/commit/2f7b851917e8c21307a62cca1a3865cc6073b0e3))
* don't start or restart the stack during install and update ([#169](https://github.com/kaiitunnz/waypoint/issues/169)) ([507dd98](https://github.com/kaiitunnz/waypoint/commit/507dd98deea436c08e841a71c5949c0f44f19bb6))
* persist WAYPOINT_HOME only to the primary shell profile ([#170](https://github.com/kaiitunnz/waypoint/issues/170)) ([6cc2e87](https://github.com/kaiitunnz/waypoint/commit/6cc2e87f2bfb0617e613ec62545c8aec7b5d7a4e))

## [0.1.1](https://github.com/kaiitunnz/waypoint/compare/v0.1.0...v0.1.1) (2026-06-25)


### Bug Fixes

* don't let build-generated files block waypointctl update ([#167](https://github.com/kaiitunnz/waypoint/issues/167)) ([a11530f](https://github.com/kaiitunnz/waypoint/commit/a11530f686b0bd5b5e0bc5b3fee7a8df1c585acd))

## 0.1.0 (2026-06-24)


### Features

* add CI, release-please versioning, and a bootstrap installer ([#137](https://github.com/kaiitunnz/waypoint/issues/137)) ([4134c02](https://github.com/kaiitunnz/waypoint/commit/4134c0251d0dbb76b2251f27445c18ad482c8130))
* add claude_tty backend plugin (Phase 1 MVP) ([87a683c](https://github.com/kaiitunnz/waypoint/commit/87a683cf85f531f043d57a941552ba329810d392))
* add CLI to upload session attachments ([#160](https://github.com/kaiitunnz/waypoint/issues/160)) ([9715858](https://github.com/kaiitunnz/waypoint/commit/9715858b337ac8afc38076e3c450786ee814ae8b))
* add orchestration-focused CLI ergonomics ([fa7a197](https://github.com/kaiitunnz/waypoint/commit/fa7a197ed88c6f1d4f66eb4af32212f1995cd53f))
* add recursive help command to the waypoint CLI ([407d147](https://github.com/kaiitunnz/waypoint/commit/407d1474077f316f22f306d65f4ac5aa804b187b))
* add recursive help command to waypointctl ([2a4c05f](https://github.com/kaiitunnz/waypoint/commit/2a4c05f16cfadb39f32c643539fb44dcca281e99))
* add sessions set-permission-mode command ([b6a41d4](https://github.com/kaiitunnz/waypoint/commit/b6a41d4b3e0c042cc1a44ce0a32041f238f268c6))
* auto-accept workspace-trust prompt for claude_tty sessions ([9243f00](https://github.com/kaiitunnz/waypoint/commit/9243f00e4028ba79c630b9bd484833eba71b7955))
* bring claude_tty to capability parity with claude_code ([3b3ddf9](https://github.com/kaiitunnz/waypoint/commit/3b3ddf98dc232cfc19a940050166de36174557e8))
* clean up worktree branches on session delete and reap ([f006a58](https://github.com/kaiitunnz/waypoint/commit/f006a5831a57acb85033787829663820863b1943))
* fold Task tool stream into TodoWrite snapshots in claude_tty normalizer ([f04ae43](https://github.com/kaiitunnz/waypoint/commit/f04ae437a965755ced27991cd0c6b8a81069eb43))
* let claude_tty change settings on a running session ([b034a48](https://github.com/kaiitunnz/waypoint/commit/b034a4811d0fe225d668597b7b77a4640b0571e7))
* make the composer interrupt an always-available lead-cluster control ([57d616f](https://github.com/kaiitunnz/waypoint/commit/57d616f7e4d109e21ec24b24925da921a6c2bc68))
* open transcript filesystem paths in the workspace panel ([#158](https://github.com/kaiitunnz/waypoint/issues/158)) ([e3a1d12](https://github.com/kaiitunnz/waypoint/commit/e3a1d129de9df364821414bdfe6b792fefefac52))
* redesign the session composer as a command-bar capsule ([783c23f](https://github.com/kaiitunnz/waypoint/commit/783c23fa57fe3f7a5ef81223127144a1d4b9b8ca))
* send follow-up messages while the agent is busy ([efbfd6c](https://github.com/kaiitunnz/waypoint/commit/efbfd6cf56564c56bf9e3c648a5575e4dc58f1ef))
* surface AskUserQuestion prompts in claude_tty sessions ([3d41831](https://github.com/kaiitunnz/waypoint/commit/3d41831f6de9437c8a3133027a0ecceb73e6c10e))
* surface Claude TUI slash commands in claude_tty autocomplete ([7322551](https://github.com/kaiitunnz/waypoint/commit/73225515546bcfe668b18cf4e349353a36cb9e08))
* syntax highlighting and refresh controls in workspace preview ([#159](https://github.com/kaiitunnz/waypoint/issues/159)) ([765fe7d](https://github.com/kaiitunnz/waypoint/commit/765fe7d85b92d58720f9070e62e7fe54b8fec071))
* warn on an unknown --model at session start ([28119f7](https://github.com/kaiitunnz/waypoint/commit/28119f7865301eeb1b1ff377a3c33a8eb5bb9a5c))
* wire live approval detection and keystroke dispatch for claude_tty ([c156b70](https://github.com/kaiitunnz/waypoint/commit/c156b705576d90bca564696662ae1f29c03e4a55))
* workspace file side-dock and full-page browser ([#161](https://github.com/kaiitunnz/waypoint/issues/161)) ([09399e7](https://github.com/kaiitunnz/waypoint/commit/09399e7e234c255bb8ad26438ac361af527b37b1))


### Bug Fixes

* avoid replaying the transcript when resuming a claude_tty thread ([c6b186c](https://github.com/kaiitunnz/waypoint/commit/c6b186cc77c7a3233a11e50ffad26c81660628e6))
* claim a claude_tty approval before its keystroke await ([7033cf2](https://github.com/kaiitunnz/waypoint/commit/7033cf2f979cf7b81bf3f3791ff338ab4d9fe5bf))
* clarify waypoint CLI skills and permission inheritance ([7f50d06](https://github.com/kaiitunnz/waypoint/commit/7f50d06dd55230cb66038d0abc1ac612de8ea627))
* classify AskUserQuestion dialogs that have no inline free-text option ([c4ecf7d](https://github.com/kaiitunnz/waypoint/commit/c4ecf7dd2296ad04506e0b269c4b3857d8c21f93))
* classify single-question AskUserQuestion dialogs ([bc328ef](https://github.com/kaiitunnz/waypoint/commit/bc328ef14bda421a787108b2b28be0c0d0ba298f))
* coerce non-serializable option defaults in recursive help ([fdba289](https://github.com/kaiitunnz/waypoint/commit/fdba289a3296477f3db3a44bb786bdc4b1c67c79))
* declare click as a direct waypointctl dependency ([74e37a2](https://github.com/kaiitunnz/waypoint/commit/74e37a228af14a908cb74bf3b32a741db59d0d30))
* detect a dead tmux pane in describe_target ([badff75](https://github.com/kaiitunnz/waypoint/commit/badff756ca8223a99a1b2af691184a4d767f2305))
* detect claude_tty approvals regardless of stored permission mode ([1a7615f](https://github.com/kaiitunnz/waypoint/commit/1a7615fc1134c0676f1fe816d548c52f313a5e61))
* don't defer the turn-complete note on an abnormal thinking-only stop ([df4eaa8](https://github.com/kaiitunnz/waypoint/commit/df4eaa8ce16c85b3eb73b729709fad10066c14ae))
* emit one claude_tty turn-complete note per message ([8f5111f](https://github.com/kaiitunnz/waypoint/commit/8f5111faf83a2e15ea90c877d24283fb235d8955))
* encode claude_tty transcript path like the Claude CLI ([0b3aa67](https://github.com/kaiitunnz/waypoint/commit/0b3aa67b6caa9ff8607d29b4e36f0c3e1062290b))
* harden terminal-page popover anchoring ([91f18c4](https://github.com/kaiitunnz/waypoint/commit/91f18c4b0a224cd7bf87103f18b442a155b4990c))
* keep terminal-page popovers out of the clipped pane ([d4d56d1](https://github.com/kaiitunnz/waypoint/commit/d4d56d1a24e70fc93614149be74ecab2f622afca))
* make claude_tty dialog detection robust to live pane reality ([ed4f4c7](https://github.com/kaiitunnz/waypoint/commit/ed4f4c7156039bac077340e54fae815027722567))
* match the bottom-most claude_tty dialog block ([eaf00d9](https://github.com/kaiitunnz/waypoint/commit/eaf00d913a94695e1161b9f92852ae37c12c302e))
* prevent duplicate claude_tty approval emit after response ([4ba64dd](https://github.com/kaiitunnz/waypoint/commit/4ba64dda6d02a2f0d45ebbc09d46492a11fcdca5))
* resolve a claude_tty session to idle after a declined tool ([5fa72a5](https://github.com/kaiitunnz/waypoint/commit/5fa72a57851113557797f876ee0470da1d020bc6))
* resume a claude_tty restart only when the thread has a conversation ([b1b056d](https://github.com/kaiitunnz/waypoint/commit/b1b056dd8f643d9e0f9044665f1e117a6af8eb26))
* slim the terminal composer meta row ([8f560c7](https://github.com/kaiitunnz/waypoint/commit/8f560c71423c2c0ed81db405ae983cb2a0ebb12a))
* surface /compact and other Claude built-ins for claude_code ([602bc27](https://github.com/kaiitunnz/waypoint/commit/602bc27a5c43bda13aa67cbcf0f0e54db1cff744))
* surface runnable groups in recursive help ([8fecb9b](https://github.com/kaiitunnz/waypoint/commit/8fecb9b879d7caac93f2f2c0c4f202334f2aedc6))
* thread backend catalog through frontend capability checks ([54f66d6](https://github.com/kaiitunnz/waypoint/commit/54f66d6c639c3cea075a7f459a34ff961757de47))
* treat 'accept' as a tool approval and clear pending on interrupt ([d044904](https://github.com/kaiitunnz/waypoint/commit/d04490430c47a647c576e2ff490c37e4e7a875bf))
