# 快手直播监控 · AstrBot 插件

订阅快手主播，确认开播或关播后向订阅所在群聊／私聊发送文字通知。普通快手和极速版分享链接共用解析；极速版链接必须能跳转到受支持的主播页。本插件不包含录制、弹幕或奖励功能。

当前版本：`v0.3.0`，要求 AstrBot `>=4.29.4,<5`。使用插件可视化视图、异步 `initialize/terminate`、`StarTools.get_data_dir` 和 `Context.send_message` API；声明的兼容范围不等于真实 AstrBot 安装验证已完成。

## 安装

1. 在 AstrBot 后台进入插件管理，使用「上传插件／ZIP 安装」选择本轮交付的 `astrbot_plugin_kuaishou_live-v0.3.0.zip`。若当前版本没有 ZIP 安装入口，在 `data/plugins/` 下新建 `astrbot_plugin_kuaishou_live` 文件夹，将 ZIP 中的全部文件解压到该文件夹，确认 `main.py` 位于该文件夹第一层。
2. 重新加载插件；若提示缺少依赖，在 AstrBot 实际运行的 Python 环境安装 `requirements.txt`。运行依赖只有 `aiohttp>=3.11,<4`。
3. 在要接收通知的群聊或私聊中，使用 AstrBot 管理员账号发送订阅指令。

不需要在当前电脑新建或启动 AstrBot。本目录是源码和隔离测试环境，没有部署到正在运行的机器人。

## WebUI 可视化管理

登录 AstrBot 后台，依次进入 **插件 → 快手直播监控 → 可视化视图 → dashboard**。页面文件位于 `views/dashboard/`，复用 Dashboard 登录和宿主注入的 `window.AstrBotPluginView` bridge API，无需单独登录，也不启动独立生产端口。直接打开 HTML 文件不能管理插件；不要将开发预览服务作为部署入口。

管理页采用快手深色中性色与红色强调的紧凑布局，提供订阅管理、监控状态和设置，不提供推荐流、直播播放器或录制功能。

- **订阅**：只能向已从聊天登记、且当前仍有订阅的会话添加主播。首次使用先在目标群聊或私聊发送 `/快手直播 订阅 <主播链接>`；页面不接受手填群号或任意消息目标。取消订阅按主播和会话操作，不影响其他会话；若会话已无任何订阅，需重新从聊天登记。
- **关注筛选**：绑定自己的快手网页账号后，可读取「我的关注」列表（含正在直播的关注与全部关注），按关键词、直播中／未开播、已监控／未监控筛选候选主播，勾选后批量加入所选已登记会话，或对单一位主播直接订阅。账号绑定在面板内粘贴快捷方式的单行网页 Cookie 完成：保存前会调用快手账号接口校验，校验失败不会保存；页面只显示账号名称与 principalId，不回显 Cookie。也可随时「校验账号」「更换 Cookie」或「解除绑定」；解除绑定只清除插件配置中的 Cookie，不影响已保存的订阅。
- **状态与查询**：查看主播最近成功状态、未知状态、确认进度及待发送通知。手动查询不推进监控的连续确认次数，也不触发状态转换通知。
- **设置**：检查间隔、开关播确认次数、主播上限、关播通知和聊天管理员限制可保存后即时生效，无需重载。修改会清除尚未确认的变化计数；关闭关播通知会移除尚未发送的关播提醒。页面通过 `revision` 检查并发修改，发生冲突时拒绝覆盖，请刷新后重新编辑。
- **Cookie**：面板「关注筛选」页可写入、校验、解除绑定 Cookie，设置页只显示「已配置／未配置」；任何接口都不会读取或返回 Cookie 值。仍可在 AstrBot 原生插件配置页填写或删除 Cookie，再重新加载插件。绑定后读取的关注列表仅在进程内缓存 60 秒用于面板展示，不写入订阅数据文件。

如果保存设置后提示「设置已保存并生效，但监控数据保存失败」，表示框架配置已保存，后续监控数据写入失败；接口会明确返回 `ok=true`、`warning` 和 `paused=true`。此时监控与通知已暂停，请检查插件数据目录的空间、权限和文件状态，再重新加载插件，不要将其理解为配置未保存而反复提交。

视图未出现时，检查 AstrBot 版本、插件启用状态以及 `views/dashboard/index.html`，重载插件后刷新插件详情页。生产入口及 bridge 行为依据 [AstrBot 插件可视化视图文档](https://docs.astrbot.app/dev/star/guides/plugin-pages.html)；真实框架加载仍须按下方验证范围进行部署验收。

## 指令

所有指令都可以将 `/快手直播` 换成 `/kslive`。

```text
/快手直播 帮助
/快手直播 订阅 <主播直播分享链接或主播主页链接>
/快手直播 取消 <链接或列表显示的 principalId>
/快手直播 列表
/快手直播 查询 <链接或 principalId>
/快手直播 状态
/快手直播 清空
```

支持的直达路径包括 `live.kuaishou.com/profile/<id>`、`live.kuaishou.com/u/<id>` 和快手分享站点的 `/fw/live/<id>`。分享文案中含 `https://v.kuaishou.com/…` 等快手短链也可解析，所有 HTTP 跳转均逐次验证官方域名。不能直接将短视频作品链接、昵称或普通个人主页中的快手展示号当作直播身份。也可以输入已经确认正确的接口 `principalId`。

订阅持久化仅保留主播 `principalId`、展示名称、会话 UMO、检测状态和待发送通知；原始分享链接与跳转链接只在解析时使用，不写入订阅文件或备份，避免保存分享追踪参数。沿用 biliup 对直播路径标识的映射方式，并不保证所有分享链接变体都可用。若短链不能识别，请从主播直播间重新复制分享链接。使用列表里的 ID 取消订阅不依赖分享短链当前是否有效。

订阅、取消和清空默认仅 AstrBot 管理员可用，权限在指令处理代码中校验。通知发给执行订阅的会话；在两个群订阅同一主播时只轮询一次，分别通知。列表仅展示当前会话的订阅；查询可以查询提供的公开主播，不会推进监控的连续确认次数。`/快手直播 清空` 删除当前会话的全部订阅和待发送通知，同时从自动备份中去除已撤销会话；不影响其他会话。

## 检测和通知行为

- 首次成功检测只建立基线，不补发当前已开播状态；需要立即了解状态时使用「查询」。基线和待发送通知会在重新加载后恢复。
- 默认每 120 秒检查一次，连续 2 次确认开播、3 次确认关播。检测延迟通常约 2～4 分钟／4～6 分钟，另加网络耗时与轮询调度延迟。
- 直播详情接口只在 `data.result == 1` 且直播数据完整时判开播；`22/671` 按参考实现判为未开播。其他码、空流、空页面、访问验证、超时均判「未知」。
- 详情接口不可用时，尝试用户资料接口：要求成功码 `1`、非空作者名称和布尔 `living`；网页回退仅接受明确离线提示或包含有效作者与直播流的数据。网页默认的空作者、`living=false` 不作为关播依据。
- 失败时保留上次状态，清空尚未确认的变化，并退避到最长 30 分钟重试。列表会标明未知及最近成功时间。
- 通知保存后发送，失败按会话重试，最多 6 次或 1 小时；状态再次变化时用新通知替换旧待发送通知。发送成功与保存确认之间若进程意外终止，重启后仍可能重复发送一次。
- 关播时仅在插件实际观察到开播转换后显示观测时长，不将初次发现主播正在直播的时刻当作真实开播时间。

## 配置

在 AstrBot 原生插件配置页修改后，重新加载本插件生效；WebUI 支持的检测和通知设置可即时保存，具体见上方说明。

| 配置 | 默认值 | 含义 |
| --- | --- | --- |
| `check_interval` | 120 | 检查间隔，秒，实际限制 60～3600 |
| `live_confirmations` | 2 | 连续开播确认次数，1～10 |
| `offline_confirmations` | 3 | 连续关播确认次数，1～10 |
| `request_timeout` | 15 | 单次 HTTP 请求超时，秒，5～60 |
| `kuaishou_cookie` | 空 | 可选快手网页 Cookie，仅发送给 `live.kuaishou.com`；可在面板关注筛选页校验绑定，也可在原生配置页填写 |
| `admin_only` | true | 仅 AstrBot 管理员可订阅／取消／清空；只有显式布尔 false 才关闭此限制 |
| `notify_offline` | true | 是否发送关播通知 |
| `max_channels` | 30 | 整个插件主播上限，1～200 |

Cookie 只能填入可信 AstrBot 实例的插件配置页或面板关注筛选页，不要发到聊天中或提交仓库。配置项已设置 `secret: true`，只遮罩显示，不提供加密；面板绑定接口同样只写不读，不返回 Cookie。配置文件的保护仍取决于 AstrBot 管理后台和操作系统访问权限。Cookie 不保证解除平台访问限制。绑定账号只读取关注列表与直播状态，不会自动关注、取消关注、发弹幕或发送消息；关注列表仅用于在面板中筛选后再由你手动订阅。平台主动消息能力由 AstrBot 适配器决定；例如 QQ 官方机器人不能按本插件所用方式主动向任意会话发消息，需使用支持 `Context.send_message` 的适配器。网络请求默认不读取系统代理环境变量。

## 数据安全与恢复

本版参考 AstrBot [插件开发要求](https://docs.astrbot.app/dev/star/plugin-new.html)、[插件存储](https://docs.astrbot.app/dev/star/guides/storage.html)、[插件配置](https://docs.astrbot.app/dev/star/guides/plugin-config.html#secret)、[消息事件与权限](https://docs.astrbot.app/dev/star/guides/listen-message-event.html)、[主动消息](https://docs.astrbot.app/dev/star/guides/send-message.html)和[插件可视化视图](https://docs.astrbot.app/dev/star/guides/plugin-pages.html)文档，并以 [AstrBot v4.29.4 固定源码](https://github.com/AstrBotdevs/AstrBot/tree/61335414433db721b3f7ecc93f90deafe0a59d78)核对所用 API。这里列出的是实现依据，不替代真实框架运行验证。原子写入、备份和进程锁是本插件额外实现的保护，不是框架提供的加密保障。

- 通过 `StarTools.get_data_dir(PLUGIN_NAME)` 保存到 `data/plugin_data/astrbot_plugin_kuaishou_live/`，不将运行数据放在插件源码目录，更新插件不覆盖订阅。
- `subscriptions.json` 保存最小订阅数据，`subscriptions.json.bak` 保存上一版成功写入前的数据，并滤除已撤销的会话。两者均为 JSON 明文，包含群聊／私聊会话标识及订阅关系，应按私人数据保管。Cookie 不写入这两个文件，插件也不把 Cookie、原始请求正文和完整异常堆栈输出到消息或日志。
- 使用随机临时文件、写入刷新及同目录原子替换；替换失败时保留主文件，暂停监控和修改。最多加载 8 MiB，拒绝重复字段、非法类型、非有限数值、超限记录，以及未关联到订阅的通知目标。
- 使用操作系统文件锁防止遵守该锁的多个插件实例同时使用同一目录；`subscriptions.lock` 是锁文件，不要在实例运行时删除它。进程退出由操作系统释放锁。检测到主文件被外部修改或删除时停止覆盖和发送，请停用插件后再进行手动恢复。
- 文件损坏时不自动清空或覆盖，也不静默回滚到旧备份。恢复前先停用插件，保留损坏文件的副本，确认 `.bak` 内容和平台实例标识正确，再用备份恢复主文件并重新加载。恢复的通知可能重发，建议检查待发送队列。只有一个自动备份，不替代服务器的定期备份。
- 临时文件由安全临时文件 API 创建，POSIX 系统使用 0600 文件权限，新建专属目录请求 0700；已有目录不会自动改权限。Windows 继承目录 ACL，需由部署者保证只有 AstrBot 服务账号和管理员可读写。非本次运行系统上的权限分支尚未实机验证。
- 通知只使用事件取得的原始 UMO，不把聊天中的裸群号或任意文本作为发送目标；加载和发送前校验群聊／私聊标识及其订阅关系。保持 UMO 原样以支持会话隔离，不把它解析成永久群 ID。调整平台实例或会话隔离配置后需重新核对订阅。
- 解析分享链接一律不携带 Cookie。带凭据请求仅用于程序构造的 `live.kuaishou.com` 状态接口、账号接口、关注接口和主播页，并禁止跟随重定向。请求使用 HTTPS、逐次验证官方域名、限制响应大小，DNS 解析到私网／回环／链路本地地址时停止；Cookie 拒绝换行和控制字符。面板绑定账号时先用独立临时客户端校验，成功后才保存配置并替换运行中的 Cookie；任何响应、订阅文件、日志和错误信息都不包含 Cookie 值。关注列表条目只保留 principalId、名称、开播状态与标题，并限制单次读取页数与条数。
- 卸载或重载时取消轮询、拒绝新操作，等待已进入服务的指令结束，再关闭客户端和释放数据锁。

`/快手直播 清空` 清理当前会话的数据及自动备份中的对应订阅；不会清除 AstrBot 自己的聊天记录、框架配置中的 Cookie 或外部备份。删除 Cookie 请在插件配置中置空并重新加载，需要撤销登录态时还应在快手端退出相关会话。若数据目录、备份或框架配置已被泄露，应按其内容分别处理。

这些措施降低误覆盖、越权推送和凭据误传的风险，不承诺抵御拥有同一系统账号／管理员权限的恶意进程，也不提供磁盘加密或断电后绝不丢失的保证。部署时保护 AstrBot 后台登录、配置文件和数据目录，避免向不可信人员提供运行日志或服务器备份。

## 验证范围

- 本地 Python 回归 **98 项通过、0 失败**，Ruff 检查与格式检查通过；WebUI DOM 交互回归 **31 项通过、0 失败**，覆盖默认订阅页、关注筛选绑定与批量订阅、暂停后弹窗提交拦截、订阅目标限制、设置 revision 冲突、二阶段保存警告、XSS 文本与本地演示隔离。界面已在本机合成数据预览的内置浏览器中检查桌面与手机宽度渲染。安全回归覆盖原子替换失败、损坏／超限数据拒绝、跨进程锁、外部文件改动、备份会话清理、Cookie 发送范围、账号绑定校验失败不保存、Cookie 不回显、私网解析拦截和停止时的并发操作。聊天入口、Dashboard bridge 和接口测试使用 API 替身或模拟数据，不等同真实框架加载；这些测试也不代表能抵御有系统写权限的主动攻击者。
- 已匿名请求公开源码中的 `cym030000` 样例：直播详情 HTTP 200、`data.result=2`；主页 HTTP 200，但作者资料为空。按本插件规则应显示「未知」，没有将其判为关播。
- 账号信息接口 `live_api/baseuser/userinfo`、关注接口 `live_api/follow/living` 与 `live_api/follow/all` 的路径和参数核对自快手直播网页端当前前端脚本，响应结构另参考公开开源实现并做了兼容解析；未使用真实登录 Cookie 完成端到端实测。首次使用请先在面板绑定并查看账号名称，再读取关注列表；若快手调整接口或触发访问限制，会按错误提示处理而不会写入或覆盖订阅。
- 未接入实际 AstrBot 机器人，未验证真实 Dashboard 登录、bridge 端到端加载及主动消息投递，未验证真实主播从开播到关播的完整过程，也未收到用户提供的真实极速版分享样本。首次部署需先执行「查询」，确认当前网络和登录态能返回有效数据，再观察真实状态变化与通知。

## 参考实现

本插件独立实现，没有直接复制以下仓库的业务代码。以下对比限定于所查阅版本，用于说明交付目标和参考范围。

| 实现 | 本轮核对的能力与用途 |
| --- | --- |
| `live-monitor` / `live_notice` | 聊天指令管理直播订阅和通知；所查阅提交没有快手适配。 |
| `github_bridge` | 本地示例展示 `views/dashboard`、Dashboard 登录复用与 bridge API 的集成方式。 |
| 本插件 | 快手专用订阅、状态检测、会话通知和可视化管理，独立实现。 |

接口与框架依据：

- [qzuser/live-monitor](https://github.com/qzuser/live-monitor/blob/c258b9b5cac773633d0a0e77114d6af3ca37f290/main.py#L822)：参考多平台直播检测、订阅、轮询及通知的组织方式；该提交自身没有快手适配。
- [PiaoL/astrbot_plugin_live_notice](https://github.com/PiaoL/astrbot_plugin_live_notice/blob/e5b18913feddda4f27b7e4fcc344c8eec57429b5/main.py#L551)：参考会话独立订阅与通知模式；该提交自身没有快手适配。
- [biliup 快手实现](https://github.com/biliup/biliup/blob/2912b4f635c6d8a25a69b5748935c54d700d69c1/crates/biliup/src/downloader/live/kuaishou.rs#L72)：直播路径映射、详情接口及离线码依据。
- [streamget 快手实现](https://github.com/ihmily/streamget/blob/016a8d6fbef4f5f14c0ec986dc3528c5a22235ab/streamget/platforms/kuaishou/live_stream.py#L25)：用户资料接口与网页直播字段依据。
- [GitHub Bridge](https://github.com/suiren0219/astrbot_plugin_github_bridge)：参考本地已有项目的插件视图集成方式；未复制其页面或业务实现。
- [AstrBot v4.29.4 固定源码](https://github.com/AstrBotdevs/AstrBot/tree/61335414433db721b3f7ecc93f90deafe0a59d78)：生命周期、配置、会话 UMO、主动消息及可视化视图 API。

## 开发检查

```text
python -m pip install -r requirements.txt pytest ruff
python -m pytest tests -q
python -m ruff check .
python -m ruff format --check .
```

测试只使用合成或模拟数据，不向真实群聊发送消息。

交付包使用 `tools/package.py` 的明确白名单：根目录的 `__init__.py`、`main.py`、`monitor.py`、`kuaishou.py`、`service.py`、`panel.py`、`metadata.yaml`、`_conf_schema.json`、`requirements.txt`、`README.md`，以及 `views/dashboard/index.html`、`style.css`、`app.js`。不包含测试、`tools/`、`.venv/`、`.ui-test/`、运行数据、Cookie 或其他未列出的文件。

```text
python -I tools/package.py --check
# 仅在本轮源码冻结、最终检查完成后生成交付包；输出路径必须不存在。
python -I tools/package.py --output ../astrbot_plugin_kuaishou_live-v0.3.0.zip
python -I tools/package.py --verify ../astrbot_plugin_kuaishou_live-v0.3.0.zip
```

脚本校验所需文件和前端外链资源，拒绝符号链接，固定归档顺序、时间戳及文件权限，并检查 ZIP 完整性与打包前后源码字节一致性。已有归档不会被覆盖；同一份源码在同一 Python/zlib 环境中生成相同 ZIP。`--check` 只检查源码，不创建归档。
