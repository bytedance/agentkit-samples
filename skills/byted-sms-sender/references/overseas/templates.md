# 国际/港澳台短信模板与 Sender ID

国际/港澳台短信（`area="overseas"`）与国内短信规则不同：
- **没有国际签名审批流程**，也**不需要**国内实名资质、三网运营商报备或国内引流链接/号码报备。
- 国际通道类型只有两种：`I18N_OTP`（国际验证码/通知类）与 `I18N_MKT`（国际营销类）。具体消息组已启用的类型见 `message-group-detail` 的 `enabledChannelType`。
- 如需查可用消息组，仍使用 `list-message-groups` / `message-group-detail`。

App 接入及开发者所需字段见[接入清单](app-integration.md)。

## 查询国际模板

使用共用命令 `list-templates`，显式传 `--area overseas`（MCP 下调用 `execute_sms_read_action`，通过 `argv` 传参，如 `argv=["list-templates","--area","overseas","--sub-account","<组ID>","--channel-type","I18N_OTP"]`）。

- 传 `--sub-account <消息组ID>` 时先查本组自建模板。完整列举可按 `nextPageIndex` 续查，自建末页的 `nextSource=public` 表示下一页进入公共目录。`totalKnown=false` 表示目录总数未知。省略消息组可直接查当前账号的公共模板。可按 `--template-id`、`--name`、`--channel-type` 或 `--keyword` 筛选。
- 记录的 `source` 标明自建或公共，变量名可从 `variableNames` 或正文读取。本组自建正式模板（`isOrder=false`、`status=3` 通过或 `5` 免审）排在最前。审核中的申请为 `isOrder=true`、`status=1`。
- 推荐模板时，按 `--channel-type` 查本组自建，有合适的就结束查询。否则省略 `--sub-account` 查公共模板。若用 `--keyword` 没找到合适模板，去掉关键词再按用途查。找到后给出模板编号，有变量时说明填法。客户已提供文案时，说明能否原样使用。仍无合适模板时再建议申请。
- 按 `--template-id` 查来源未知的编号时，自建未命中会补查公共目录。公共模板按账号可见性选用。`needWhitelist=true` 表示模板要求白名单，`currentAccountInWhitelist=true` 表示当前账号命中该模板的白名单。

## 申请国际模板

国际模板申请只需 4 项核心业务信息（**无需签名**）：
- `subAccount`：消息组 ID（必填）
- `name` 为必填模板名称，最多 50 个字符，UTF-8 编码最多 100 字节。
- `channelType`：`I18N_OTP` 或 `I18N_MKT`（必填）
- `content`：模板正文，变量格式 `${name}`，变量名仅支持英文、数字和下划线（必填）
- `desc`：模板用途（可选，最多300字符）
- `shortUrlConfig`：短链配置（可选，仅 `I18N_MKT` 允许启用）

### 默认私密申请页面

已核实消息组后，用 `open_overseas_template_form(prefill={...})` 打开页面，`prefill` 必须包含
`subAccount`，其余仅传已确定的 `name`、`channelType`、`desc`、`content`，不传签名、短链或提交结果。
保存 `flowId`，用 `ensure_overseas_template_visible` 确认可见；浏览器续接使用
`open_overseas_template_in_browser(flowId)`。无 MCP 时运行：

```text
overseas-template-wizard --params '{"subAccount":"<消息组ID>","name":"登录验证码","channelType":"I18N_OTP","content":"Your code is ${code}."}' --display host
```

客户可以编辑名称、类型、用途和正文；消息组固定为本次已核实的组。页面核实消息组启用状态及国际通道，
不展示短链选项、计费估算、签名或资质字段。`${volc_sms_url_token}` 为保留变量，不能使用。
正文保留原始空格、换行和链接；仅提示首尾空白，不自动删除。页面原文及确认版本不进入模型工具结果。

点击“核对模板申请”只生成预览；客户核对原文、变量和消息组后，勾选确认并点击“确认提交模板”才申请。
字段改变或账号/组状态变化后须重新核对。页面受理不代表审核通过。
有模板编号时查询原模板审核，只有申请单号或结果未知时可查本组同名记录，但同名命中不证明是本次申请。
未知结果锁定提交，不自动重发。客户完成核对后点击“完成并关闭”，再用
`get_overseas_template_result(flowId)` 读取公开终态；主动取消用 `cancel_overseas_template_form(flowId)`。

### 会话回退

网页不可用或客户明确选择会话时，沿用下面的现有预览/确认命令，不跳过网页默认入口。
页面关闭后的结果未知先查询原请求，不能再用会话命令重新申请。

按官网说明，长度含签名。纯英文单条最多 160 个字符，超出后每条 153 个。非纯英文单条最多 70 个字符，超出后每条 67 个。[火山引擎国际及港澳台短信计费说明](https://docs.volcengine.com/docs/sms-service/international-and-hong-kong-macao-and-taiwan-sms?lang=zh)

| 客户要做的事 | 工具和参数 |
| --- | --- |
| 只看申请预览 | 调用 `execute_sms_read_action`，传 `argv=["overseas-template-preview","--params","<模板 JSON>"]`。展示返回的完整正文、变量和确认摘要。普通链接保留查询参数和片段。 |
| 确认提交已展示的申请 | 调用 `execute_sms_write_action`，传 `argv=["overseas-template-submit","--params","<原模板 JSON>","--preview-digest","<原预览摘要>"]`。参数变更先重新预览。 |

含必须脱敏的信息时，按工具提示调整参数，或在短信控制台确认原文。CLI 使用同一组 `argv`。回执带 `templateId` 时，用 `list-templates --area overseas --custom-only` 加原消息组和模板编号查审核。暂未查到就说明结果。回执只有 `applyId` 时展示已受理及申请单号。提交结果未知时按已知条件对账。删除或撤回模板可前往短信控制台。

## Sender ID

客户可在 `From` 传入已报备的 Sender ID。本 Skill 无法从国内签名、资质或消息组核实目的地登记状态。客户没有回执时，说明“当前 Skill 无法核实”，按官方指南向原登记或办理渠道查证。仅引用已核实的办理途径；控制台是否提供查询入口须有独立依据。[官方 SID 申请指南](https://docs.volcengine.com/docs/sms-service/s-id-application-guide?lang=zh)
