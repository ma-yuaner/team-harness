# Team Harness iPhone App

SwiftUI 原生收件箱，最低 iOS 17。手机通过私有 HTTPS 读写同一个 Harness 任务库。
锁屏通知只有通用提示与任务编号，点开后由 App 鉴权读详情。手机访问凭据存入 iOS 钥匙串。

## 在自己的 iPhone 上运行

1. 安装完整 Xcode，打开 `HarnessInbox.xcodeproj`。选中 HarnessInbox target，在 Signing & Capabilities
   选择你的 Apple Developer Team。把 `com.example.harnessinbox` 改成你登记的唯一 Bundle ID。
2. 真机远程通知使用团队中启用了 Push Notifications 的 App ID 和对应的开发签名。
   Xcode Debug 对应 APNs development。选中连接的 iPhone，按 Run。手机如提示需启用开发者模式，
   按系统提示完成。这个流程不需要公开上架。
   如果 Xcode 报 profile 缺少 Push Notifications 或 `aps-environment`，先在 Apple Developer
   的 App ID 启用能力，再由 Xcode 更新 provisioning profile。真机签名成功后，用
   `codesign -d --entitlements :- /实际构建路径/HarnessInbox.app` 核对安装包的推送环境。
3. 启动已配置私有 HTTPS 的 Harness。先生成独立的手机凭据并在已有启动环境中设置
   `HARNESS_IOS_TOKEN`，客户端连接时输入同一字符串。已有 `HARNESS_TOKEN` 和需求系统入口凭据继续各司其职。
4. 打开 App，输入 Harness 的 HTTPS 根地址和手机凭据。连接后可以使用收件箱和调查指令。
   如只验收页面、接口且签名账号没有 APNs 能力，可暂时在 Xcode 关闭 Push Notifications 能力并
   清空目标的 Code Signing Entitlements 构建设置。开启真机远程通知时恢复项目提供的 entitlement。

## 启用 APNs

在 Harness 所用 Python 环境安装 `requirements-apns.txt`。把 Apple 签发的 APNs Auth Key
留在服务端私密目录，再设置以下环境变量。

| 变量 | 值 |
|---|---|
| `HARNESS_APNS_TEAM_ID` | Apple Developer Team ID |
| `HARNESS_APNS_KEY_ID` | APNs Auth Key 的 Key ID |
| `HARNESS_APNS_KEY_FILE` | 服务端 .p8 的绝对路径 |
| `HARNESS_APNS_TOPIC` | 与 Xcode target 完全相同的 Bundle ID |
| `HARNESS_APNS_ENV` | Xcode 真机 Debug 用 `development`，生产签名用 `production` |

服务进程需能通过 HTTPS/HTTP2 访问对应的 Apple APNs 主机。iPhone 可走你现有的私有 HTTPS 接入
Harness。本机 App 源码和 iPhone 都不需要 APNs 私钥。
[Apple APNs 请求说明](https://developer.apple.com/documentation/usernotifications/sending-notification-requests-to-apns)

在 App 右上角「设置」中点「开启系统通知」，系统授权后会登记这台设备。支持单设备。主动换机或
丢失设备时，可用管理凭据 POST `/workbench/ios/revoke` 清除登记，再轮换服务端手机凭据并重启。
iPhone 收件箱与网页收件箱共享事件，APNs 和 Web Push 的投递状态分别记录。

## 真机验收

1. 锁屏前打开 App 登录，确认设置显示「设备已登记」。
2. 在需求系统新建图文需求。锁屏收到提醒后，点开应进入同一个任务，状态为「等待你的指令」。
3. 点「开始调查」并锁屏。完成或需要补充时应收到第二条提醒。点开查看计划或补充后继续。
4. 记下 Harness 收件箱的 APNs 状态和手机实际显示。APNs 接受只代表投递请求被接收。

## 发版演练

服务端设置 `HARNESS_RELEASE_REHEARSAL=1` 后，接受真实报表预览的任务会显示「发版审批」。
核对代码基线与补丁摘要，点「批准发版演练」并确认。Harness 将决定和候选版本一起保存，
在临时目录验证真实预览摘要、应用已验收补丁和检查 Python 语法。结果回到该任务的
「发版演练回执」。演练在本地完成，正式发布需要登记实际调度和部署入口。
