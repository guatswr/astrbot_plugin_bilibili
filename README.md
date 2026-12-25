# astrbot_plugin_bilibili

当前版本 **v1.7.12**，支持扁平化 ATRI 卡片（含「亚托莉推荐力标识」）、群聊视频下载和 QQ 群热评及推荐力简评/算法明细合并转发。开启「智能发送」后，视频大小超限时会自动降低画质重试。详见[更新日志](CHANGELOG.md)。

这是一个为 [AstrBot](https://github.com/AstrBotDevs/AstrBot) 设计的多功能 Bilibili 插件。

## ✨ 功能特性

  - **Bilibili 视频解析**：自动识别消息中的 `BV` 号，并返回视频的详细信息。
  - **UP 主动态订阅**：
      - 支持订阅 `视频动态`、`图文动态` 和 `直播`。
      - 提供灵活的关键词和类型过滤。
      - 默认每个 UP 主检测周期为 `300` 秒（5 分钟），任务间最小间隔为 `20` 秒，可根据需要在插件配置中修改。
   - **推荐番剧**
      - 试着对 LLM 说 `推荐一些催泪的番剧，2016年之后的`。
      - 支持类别、番剧起始年份、番剧结束年份、番剧季度（一月番等）
      - 需要支持函数调用的 LLM。如 gpt-4o-mini
  - **QQ 小程序解析**：自动识别并解析 QQ 聊天中分享的 Bilibili 小程序，提取并返回直链。
  - 后续还会增加更多功能！！

![image](https://github.com/user-attachments/assets/972b2b99-b801-45cf-a882-6d841c9e8137)
## 🚀 安装

- 在插件市场下载
- 通过以下指令进行安装：

```shell
plugin i https://github.com/guatswr/astrbot_plugin_bilibili
```

## ⚙️ 配置

### 群聊自动下载视频

在运行 AstrBot 的环境中安装 FFmpeg，确保可以执行 `ffmpeg -version`。使用 Docker 时需要在容器内安装。打开 WebUI 的插件配置，启用「群聊自动下载视频」并保存。保留对应的 BV 链接解析或 QQ 小程序解析开关。

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| 群聊自动下载视频（`enable_video_download`） | 关闭 | 下载和合并转发的总开关。私聊和订阅推送不触发下载 |
| QQ 群合并转发（`enable_video_forward`） | 开启 | 总开关开启后，在原 QQ 群合并发送信息卡片、视频和热评。关闭时分开发送卡片和视频，不获取评论 |
| 合并转发热评条数（`video_hot_comment_count`） | 3 | 取 0～10 条一级评论，按点赞数降序排列。填 0 不获取评论 |
| 下载画质上限（`video_quality`） | 720P | 可选 360P、480P、720P、1080P，按登录权限和可用 AVC 视频流向下选择 |
| 视频时长上限（`video_max_duration`） | 600 秒 | 超过即跳过，等于上限时允许下载。只想下载 3 分钟以内的视频可填 180 |
| 智能发送（`video_smart_send`） | 开启 | 720P 超限时按顺序尝试可用的 480P、360P，首个符合限制的版本只发送一次。关闭后超限直接跳过视频 |
| 视频大小上限（`video_max_size_mb`） | 100 MB | 每档音视频合计大小和最终 MP4 均受限制。重试复用音频，累计流量可能超过此值。1 MB = 1024² 字节 |
| QQ 视频传输方式（`video_transport`） | auto | 可选 auto、callback、local、base64，仅影响 aiocqhttp |
| Base64 视频上限（`video_base64_max_mb`） | 8 MiB | 按编码前 MP4 大小判断，0 禁用，最高 32 MiB。编码后数据量增加约三分之一 |

在 QQ 群（aiocqhttp）分享 BV 号、视频链接、b23.tv 短链或 B 站视频小程序后，机器人会等待下载完成，再向当前群发送一条合并转发。首条包含当前主题的卡片（支持 ATRI）和视频链接，之后是 MP4 和每条热评的昵称、点赞数及正文。已有用户若启用了自动下载，升级后会默认合并转发。其他平台仍分开发送。

多分 P 视频按稿件总时长判断，仅发送第一 P。视频超限或下载失败时仍发送卡片和可用热评。评论关闭或请求失败时跳过评论。发送结束后自动清理临时文件。

#### QQ 视频跨容器传输

AstrBot 与 NapCat 分容器运行时，建议将 AstrBot 全局 `callback_api_base` 配成 NapCat 可访问的内网服务地址，使用实际服务名和容器端口。不要填 NapCat 自己的 localhost，也无需将面板开放到公网。先确认其他使用全局回调的适配器也能访问该地址。

- `auto` 优先回调。没有回调时，小视频优先用 Base64，大视频使用本地路径。明确取件失败时，小视频可从回调切换到 Base64，或从 Base64 切换到本地路径。
- `callback`、`local`、`base64` 固定使用指定方式。回调需要有效地址，本地路径要求两端在相同路径可读取同一文件，Base64 受上限和适配器支持情况限制。没有共享目录时，大视频需要可用的回调。
- 带视频的合并转发被明确拒绝且无可用备用方式时，先合并转发卡片和热评。如果仍被拒绝，才尝试分开发送卡片和热评。超时或结果不明时停止重发。

### 登录配置

插件至少需要配置 `sessdata` 才能正常获取 Bilibili 数据。
以下是两种配置方式：
1. 参考 [此指南](https://nemo2011.github.io/bilibili-api/#/get-credential) 获取你的 `sessdata`。

<img width="1453" alt="image" src="https://github.com/user-attachments/assets/d5342767-8e5c-4222-81da-f1cdb4b30c95">

2. 使用`/bili_login`指令获取登录二维码，扫码登录后插件会自动获取并保存凭据。
此方式有利于解决[issue #58](https://github.com/Soulter/astrbot_plugin_bilibili/issues/58)所述412问题。不推荐使用主账号登录。


## 📖 使用说明

### 订阅管理页面

AstrBot `>= 4.26.0` 可在 WebUI 的「插件详情 → 订阅管理」打开 Plugin Page，集中管理会话订阅。页面还支持上传自定义渲染头像，图片会保存到插件数据目录并替换订阅成功、直播和视频信息卡片中的默认头像；可随时恢复默认图片。

> 新增 Page 目录后请重载插件；UP 主公开资料会在页面中按需查询。

### 动态订阅指令

| 指令 | 参数 | 说明 | 别名 |
| :--- | :--- | :--- | :--- |
| **bili_sub** | `<B站UID> [过滤器...]` | 订阅指定 UP 主的动态。可以添加多个过滤器（以空格分隔）以排除不感兴趣的内容。 | `订阅动态` |
| **bili_sub_list** | (无) | 显示当前会话的所有订阅。 | `订阅列表` |
| **bili_live** | (无) | 查看本群订阅的 UP 主里谁正在直播，附直播标题和直播间链接。开启图片渲染后会显示封面，封面加载失败时用文字回复。 | (无) |
| **bili_sub_del** | `<B站UID>` | 删除当前会话中对指定 UP 主的订阅。 | `订阅删除` |
| **bili_global_del** | `<SID>` | **[管理员]** 删除指定会话的所有订阅。使用 `/sid` 指令可查看会话 UMO。建议以「」包裹SID，形如`/bili_global_del 「QQ 12345:FriendMessage:67890」` | `全局删除` |
| **bili_global_list** | (无) | **[管理员]** 查看所有会话的订阅情况。 | `全局列表` |
| **bili_global_sub** | `<SID> <B站UID> [过滤器...]` | **[管理员]** 为指定会话（UMO）添加对 UP 主的订阅。建议以「」包裹SID，形如`/bili_global_sub 「QQ 12345:FriendMessage:67890」 123456` | `全局订阅` |
| **bili_sub_test** | `<B站UID>` | 测试订阅功能。仅测试获取动态与渲染图片功能，不保存订阅信息。 | `订阅测试` |
| **bili_card_style** | `[样式名]` | **[管理员]** 切换动态卡片渲染样式。不带参数查看可用样式列表。 | `卡片样式` |
| **bili_login** | (无) | **[管理员]** 获取二维码以登录。仅支持在私聊中触发。 | (无) |
| **bili_logout** | (无) | **[管理员]** 注销服务端登录态，并删除已保存的登录凭据，转而采用配置项中的sessdata（如果有） | (无) |

#### 参数说明

**1. 过滤器（过滤不感兴趣的内容）**

  - `forward`：过滤掉转发动态。
  - `lottery`：过滤掉互动抽奖动态。
  - `video`：过滤掉视频发布动态。
  - `article`：过滤掉专栏动态。
  - `draw`：过滤掉图文动态。
  - `live`：过滤掉开播和下播提醒。
  - `live_end`：仅过滤掉下播提醒，保留开播提醒。
  - `forward_lottery`：过滤掉转发的互动抽奖动态。
  - **正则表达式**：任何不属于上述保留关键字的字符串都将被视为正则表达式，用于过滤动态文本内容。

**2. 提醒选项（控制群聊 @ 提醒）**

  - `at_all`：开启后，在群聊中检测到该 UP 主发布动态或开播时，将尝试 `@全体成员`。
  - `live_atall`：开启后，仅在检测到该 UP 主**开播**时尝试 `@全体成员`（发布普通动态时不会）。
  - `at_sub`：设置后，会将当前发送指令的用户加入特定提醒列表。UP 主推送动态或开播时会专门 `@该用户`。
  - `unat_sub`：取消当前用户对该 UP 主的特定 `@` 提醒。

> **⚠️ 注意**：
> - 使用 `@全体成员` 相关的配置（`at_all` 和 `live_atall`）需要发送指令的用户拥有群管理员及以上权限，且机器人自身也必须具备群管理员权限，否则将降级为普通推送。
> - 为避免打扰群友，在检测到 UP 主**下播**时，不会触发任何形式的 `@` 提醒。

**示例**：
`/订阅动态 123456 lottery 关注`
`/bili_sub 123456 lottery 关注`
这条指令会订阅 UID 为 `123456` 的 UP 主，但会过滤掉**抽奖动态**以及动态内容中包含“**关注**”二字的动态。

> **提示**：该指令也用于更新已订阅 UP 主的过滤条件。

## 适用平台/适配器

  - aiocqhttp
  - nakuru

## 常见问题

1. 渲染图片失败  
一般是公共接口不稳定性导致，详见[issue43](https://github.com/Soulter/astrbot_plugin_bilibili/issues/43)

2. 错误代码-352 / 412  
先查看以下issue中解决方案[issue34](https://github.com/Soulter/astrbot_plugin_bilibili/issues/34)、[issue58](https://github.com/Soulter/astrbot_plugin_bilibili/issues/58)、[issue72](https://github.com/Soulter/astrbot_plugin_bilibili/issues/72)

3. AstrBot更新到4.0版本后订阅失效  
UMO结构发生了变化，已为"全局列表"指令添加了具体订阅信息，使用该指令查看后重新订阅即可。  
简便的方法是进入data/plugin_data/astrbot_plugin_bilibili文件夹修改UMO的第一部分（使用"/sid"指令了解区别）。

4. 使用新渲染模板发不出图片  
由于图文动态布局采用了纵向布局，如果图片过长，受限于qq本身机制，需以文件形式发送。  
你很可能需要在AstrBot"配置文件-系统配置"配置"对外可达的回调接口地址"

5. 生成的图片被错误裁剪或有多余区域  
始终推荐[自部署](https://docs.astrbot.app/others/self-host-t2i.html)，并且由于t2i服务更新，推荐及时更新到最新的镜像。  
本插件会始终在合适时支持更新的版本。

## 模板开发

详见[PR#53](https://github.com/Soulter/astrbot_plugin_bilibili/pull/53)
```bash
# 启动UI开发模式
cd astrbot_plugin_bilibili
python dev_ui.py
```

[astrbot-t2i-playground](https://github.com/AstrBotDevs/astrbot-t2i-playground) 也可以帮助开发和调试模板。

## Contributors

<a href="https://github.com/soulter/astrbot_plugin_bilibili/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=soulter/astrbot_plugin_bilibili" />
</a>

## 更新日志

见 [CHANGELOG.md](CHANGELOG.md)
