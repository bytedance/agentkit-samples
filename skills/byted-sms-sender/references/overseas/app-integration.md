# App 接入国际及港澳台短信

客户要用火山引擎国内站为 App 接入短信时，按已知资源做只读核对。只问如何接入时可直接说明参数，查询现有资源时使用已授权账号。收件号码由 App 在实际发送时提供。

| 开发者需要 | 从哪里核对 |
| --- | --- |
| 消息组 `SmsAccount` | 用 `GetSubAccountListForAgent` 查消息组，用 `GetSubAccountDetail` 按 ID 核对状态和启用类型。 |
| 模板 `TemplateID`、用途和状态 | 按消息组先查自建模板，省略消息组查公共模板。自建申请可按回执编号查审核状态。公共模板按当前账号的目录可见性选用，`currentAccountInWhitelist=true` 表示已命中该模板的白名单。 |
| 模板变量 | 从所选模板的 `variableNames` 或正文读取实际变量名；固定正文的变量集合为空。由谁填值取决于下方的接入方式。 |

有合适的自建模板就结束推荐。自建都不适用时，再用同一入口省略消息组查公共模板。

### App 自行生成验证码或填写普通短信变量

用 `SendSms` 传 `SmsAccount`、`TemplateID` 和 **字符串** `PhoneNumbers`。境外号码用 E.164 格式；多个号码在同一个字符串中用英文逗号分隔，最多 200 个。有变量时，将实际键值对象序列化为 JSON 字符串放入 `TemplateParam`，例如正文使用 `${pin}` 就填 `pin`。客户指定展示名时，`From` 填已报备的 Sender ID。[发送短信](https://www.volcengine.com/docs/6361/67380) · [SID 申请指南](https://docs.volcengine.com/docs/sms-service/s-id-application-guide?lang=zh)

### 火山生成并校验验证码

选 `I18N_OTP`，正文变量集合须恰好为 `code`。火山生成验证码并填入 `${code}`；`${pin}`、`${content}` 或带其他变量的模板不能原样用于托管。给开发者以下两次请求的字段。

| 步骤 | App 服务端传入 |
| --- | --- |
| `SendSmsVerifyCode` 发码 | **官网标为必填的五项**：`SmsAccount`、`Sign`（正文签名）、`TemplateID`、`PhoneNumber`（字符串，只传一个境外号码，按 E.164 保留开头的 `+` 与国家或地区码，例如 `+8869XXXXXXXX`）和 `Scene`（业务场景，如注册）。国际模板无需先办国内签名审批；Sender ID 指手机展示名。 [发码参数](https://www.volcengine.com/docs/6361/171579) |
| `CheckSmsVerifyCode` 验码 | 复用发码时的 `SmsAccount`、`PhoneNumber`、`Scene`，并传用户输入的 `Code`。 [验码参数](https://www.volcengine.com/docs/6361/171580) |

托管验证码有效期 `ExpireTime` 接受 180–1800 秒，省略或越界时实际使用 180 秒。正文写 10 分钟时填 600；正文承诺的时长超出范围时，改文案或改选模板。 [有效期说明](https://www.volcengine.com/docs/6361/171579)

`PhoneNumbers` 和 `TemplateParam` 属于上面的普通发送。托管接入按发码、验码两行交付；号码在 App 运行时提供。
