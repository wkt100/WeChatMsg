## 多账号档案与定期备份

双击 [启动留痕.cmd](启动留痕.cmd)，通过「添加已有」或「导入原始目录」为每个账号建档。选中账号点「打开最新档案」即可阅读；旧版启动器记住的档案会自动出现在列表里。

「添加已有」可以直接选择备份保存目录或具体的解密快照。选文件夹后会列出找到的快照并识别微信版本；选中后填写该账号的本人 wxid（不是昵称），再点「添加」，无需登录微信或重新解密。

网页右上角「切换档案」会按用户列出全部档案及其历史快照，点击即可直接切换阅读；命令行不带参数运行 `python -m memotrace.server` 同样有效。启动器中可用「删除档案」（仅移出清单，磁盘文件保留）和「删除选中快照」（永久删除该文件夹）清理旧备份。

选中账号后，下方「备份快照」会列出最新副本和该账号的历史备份。双击快照可直接查看。点击「同步最新消息」会为当前账号创建新快照，完成后列表自动刷新。也可以在「备份设置」里选择原始微信目录和备份位置，并开启每 24 小时自动备份。同步时需登录对应的桌面微信账号。

备份是本机完整数据库快照，不是增量备份或云同步。旧快照不会自动删除，注意磁盘空间；图片等独立媒体文件不复制，仍依赖原始媒体目录。关闭启动器后不执行备份。

## 单人消息同步与 AI 训练数据导出

只关注某一个人的消息：启动器中选中账号后点「单人同步」，可选择「好友私聊」「群成员发言」或「整群任意发言」三种范围，设置同步间隔后开始。同步期间启动器下方的「消息同步预览」表格会实时列出最近收到的消息。

同步得到的数据保存在自选的工作区目录里：

- `messages.jsonl` 追加式保存已解析的消息
- `训练数据.json` ChatGLM3 风格的训练数据
- `train.json` / `dev.json` ChatGLM3 微调所需的训练集与验证集（官方脚本要求两者都存在，样本较少时两者同源）
- `消息查看.html` 可直接在浏览器中阅读的离线页面

命令行也可用 `python -m memotrace.focus --conversation wxid_xxx --raw-dir "微信目录" --workspace "工作区"`，加 `--export-only` 可只重新导出已有数据。

表情不会进入训练数据：独立表情消息整条丢弃，文字消息里内嵌的表情占位符（如 `[旺柴]`）会被剥离，剥离后为空的纯表情消息也会丢弃；`[已收款]`、`[抖音口令]` 这类真实文本方括号内容不受影响。

## 图形化启动与批量导出

Windows 上安装项目依赖后，双击 [启动留痕.cmd](启动留痕.cmd)。窗口可以选择微信版本、原始目录和解密副本保存位置，也可以选择已有解密档案并填写本人 wxid。成功打开后会记住上次的档案位置，下次不必重新解密。浏览器自动打开，阅读时请保持启动窗口运行。

网页左侧点击「批量导出」，可勾选会话或选择「全部会话」，并设置日期范围。下载得到一个 ZIP，每个会话一个 CSV、离线 HTML 或 AI 训练 JSON 文件；JSON 跳过群聊。全部会话以会话列表为准，不包含已隐藏的公众号。右上角「导出」仍可直接导出当前会话。

## 从原始微信目录导入

在 Windows 上登录对应的桌面微信，在项目根目录执行 `python -m pip install -r requirements.txt` 安装依赖，然后运行：

```powershell
python -m memotrace.server --raw-dir 'D:\微信数据\账号目录' --output-dir 'D:\留痕档案\解密副本' --version 4
```

微信 3.x 把 `--version 4` 换成 `--version 3`。原始路径可选择账号目录，也可直接选择其中的 `db_storage`（4.x）或 `Msg`（3.x）。输出目录必须尚不存在，且在微信账号目录之外。首次导入会复用旧版检测器识别已登录账号、生成数据库副本，然后启动 [本地留痕](http://127.0.0.1:8765/)。旧检测器不支持所有微信版本；若提示检测失败，先核对账号、版本和目录。解密副本含明文聊天记录，请勿分享或上传。

微信 3.x 首次导入会尝试同时解密语音库和表情库，并从原始账号目录只读加载图片。旧副本若没有 `MediaMSG*.db` 或 `Emotion.db`，请重新导入到一个新目录。用 `--db-dir` 重开已有副本时，可加 `--media-dir "原始微信账号目录"`（其中应有 `FileStorage`）。已清理或未缓存的媒体无法恢复；自定义表情只读取本地缓存，不向外部发送请求。公众号会话仅从列表隐藏，不修改源数据库。

## 在重构版中导出聊天记录

已有**解密副本**时，可跳过上述步骤，在项目根目录运行：

```sh
python -m memotrace.server --db-dir "路径/db_storage" --me "自己的 wxid"
```

微信 3.x 请加 `--version 3`，并让 `--db-dir` 指向 `Msg` 目录。打开 [本地留痕](http://127.0.0.1:8765/)，选中会话后点击右上角「导出」。可选起止日期（包含结束当天）；日期留空则不限制该边界。导出读取所选范围内的全部消息，不限于屏幕已加载的部分。

- **CSV**：UTF-8 BOM，可在 Excel 或下方的离线 CSV 预览页中打开。可能被表格软件当成公式的内容会加上单引号作为文本保护。
- **离线 HTML**：单个文件，双击即可阅读，不需要运行服务，也不会加载外部资源。图片、语音和视频等只保留文字摘要。
- **AI 训练 JSON**：仅限私聊文字，格式为 ChatGLM3 风格的 `conversations`，将自己的回复标为 `assistant`。只导出含有效问答的片段，表情已过滤；不自动脱敏、划分验证集或启动训练。

导出文件保存在本机，可能含私人信息，分享前请检查内容。

## 在本机预览聊天记录

双击项目根目录下的 [聊天记录预览.html](聊天记录预览.html)，在浏览器中选择本项目导出的 UTF-8 CSV 聊天文件，即可浏览聊天记录。新版界面支持：

- 拖拽或点击导入 CSV，数据只在本机浏览器中处理，可断网使用，无需安装 Python
- 气泡式聊天流，系统消息、拍一拍居中显示，按日期分组；双击侧栏发送人可设为“我”，决定气泡左右位置
- 正文搜索并高亮关键词，`Enter` / `Shift+Enter` 在匹配项之间跳转，`/` 快速聚焦搜索框，`Esc` 清除
- 按发送人、消息类型、日期范围筛选，并可跳转到指定日期
- 统计面板（消息总数、发送人、活跃天数、时间跨度）
- 浅色 / 深色主题，默认跟随系统，也可手动切换；窄屏下侧栏自动变为抽屉
- 消息按每批 200 条加载，向上滚动自动加载更早的消息；图片和语音显示为 CSV 中的文字描述

## 现已支持微信4.0，[点击查看详细设计文档](https://blog.lc044.love/post/13)

<h1 align="center">我的数据我做主</h1>
<div align="center">
    <a href="https://github.com/LC044/WeChatMsg/stargazers">
        <img src="https://img.shields.io/github/stars/LC044/WeChatMsg.svg" />
    </a>
    <a href="https://memotrace.cn/" target="_blank">
        <img alt="GitHub forks" src="https://img.shields.io/github/forks/LC044/WeChatMsg?color=eb6ea5">
    </a>
    <a href="https://memotrace.cn/" target="_blank">
        <img src="https://img.shields.io/badge/WeChat-留痕-blue.svg">
    </a>
    <a target="_blank" href="https://memotrace.cn/">
        <img alt="Hits" src="https://hits.b3log.org/LC044/memotrace.svg">
    </a>
    <a href="https://memotrace.cn/" target="_blank">
        <img src="https://img.shields.io/github/license/LC044/WeChatMsg" />
    </a>
    <a href="https://github.com/LC044/WeChatMsg/releases" target="_blank">
        <img alt="GitHub release (with filter)" src="https://img.shields.io/github/v/release/LC044/WeChatMsg">
    </a>
    <a href="https://memotrace.cn/" target="_blank">
        <img alt="GitHub all releases" src="https://img.shields.io/github/downloads/LC044/WeChatMsg/total?color=3eb370">
    </a>
</div>

<div align="center">
    <a href="https://memotrace.cn/"><img src="https://memotrace.cn/img/logo%20-%20%E5%89%AF%E6%9C%AC.png" height="240"/></a>
</div>

<blockquote>
<div style="background-color: #eaf7ea; border-radius: 10px; padding: 20px; position: relative;">
  <div style="position: relative;">
    <div style="position: absolute;top: 0;bottom: 0;left: 0;width: 2px;background-color: #000000;"></div>
    <h2>前言</h2>
    <div style="text-indent: 2em;">
        <a align="center" href="https://memotrace.cn/"><img src="./doc/images/logo3.0.png"/></a>
        <p style="text-indent:2em;">我深信有意义的不是微信，而是隐藏在对话框背后的一个个<strong>深刻故事</strong>。未来，每个人都能拥有AI的陪伴，而你的数据能够赋予它有关于你过去的珍贵记忆。我希望每个人都有将自己的生活痕迹👨‍👩‍👦👚🥗🏠️🚴🧋⛹️🛌🛀留存的权利，而不是遗忘💀。</p>
        <p style="text-indent:2em;">AI的发展不仅仅是技术的提升，更是情感💞的延续。每一个对话、每一个互动都是生活中独一无二的片段，是真实而动人的情感交流。因此，我希望AI工作者们能够<strong>善用这些自己的数据</strong>，用于培训独特的、属于个体的人工智能。让<strong>个人AI成为生活中的朋友</strong>，能够理解、记录并分享我们的欢笑、泪水和成长。</p>
        <p style="text-indent:2em;">那天，AI不再是高不可攀的存在，而是融入寻常百姓家的一部分。因为<strong>每个人能拥有自己的AI</strong>，将科技的力量融入生活的方方面面。这是一场关于真情实感的革命，一场让技术变得更加人性化的探索，让我们共同见证未来的美好。</p>
        <p align="center"><strong>所以《留痕》</strong></p>
    </div>
  </div>
</div>
</blockquote>

## 3.0 全面来袭

### 全面适配微信4.0 [点击查看详细设计文档](https://blog.lc044.love/post/13)

![数据库架构设计图](./doc/images/数据库架构设计图.png)

  * 全新框架、重构底层逻辑
  * 更低的内存占用
  * 更快的导出速度

### 全新的Ui
  * 更简洁
  * 更流畅
  * 更友好
  * 前后端彻底分离


## 🍉功能
- [![](https://img.shields.io/badge/MemoTrace-官网-blue)](https://memotrace.cn/) 
[![](https://img.shields.io/badge/GitHub-black.svg)](https://github.com/LC044/WeChatMsg)
[![](https://img.shields.io/badge/Gitee-red.svg)](https://gitee.com/lc044/WeChatMsg)
[![](https://img.shields.io/badge/Download-yellow.svg)](https://memotrace.cn/)
- 🔒️🔑🔓️Windows本地微信数据库（支持微信4.0）
- 还原微信聊天界面
    - 🗨文本✅
    - 🏝图片✅
    - 拍一拍等系统消息✅ 
- 导出数据
  - 批量导出数据✅ 
  - 导出联系人✅ 
  - sqlite数据库✅ 
  - HTML✅ 
    - 文本、图片、视频、表情包、语音、文件、分享链接、系统消息、引用消息、合并转发的聊天记录、转账、音视频通话、位置分享、名片、小程序、视频号
    - 支持时间轴跳转
    - 引用消息可定位到原文
    - 分享链接、小程序支持超链接跳转
    - 合并转发的聊天记录支持展开
  - CSV文档✅ 
  - TXT文档✅ 
  - Word文档✅
- 分析聊天数据，做成[可视化年报](https://memotrace.cn/demo.html)

## 2024年度报告

### 预览

[个人年度报告在线预览](https://memotrace.cn/2024/single/)

[双人年度报告在线预览](https://memotrace.cn/2024Report/)

手机可以扫码观看

<img src="/doc/images/qrcode0.png" height="300px"/>

![](/doc/images/demo1.gif)

### 源码地址

[https://github.com/LC044/AnnualReport](https://github.com/LC044/AnnualReport)

# ⌛使用

下载地址：[https://memotrace.cn/](https://memotrace.cn/)

下载打包好的exe可执行文件，双击即可运行

**⚠️注意：若出现闪退情况请右击选择用管理员身份运行exe程序，该程序不存在任何病毒，若杀毒软件提示有风险选择略过即可，key为none可重启电脑**

## 源码运行

[使用示例](./example/README.md)
[详见开发者手册](./doc/开发者手册.md)

[AI聊天](./MemoAI/readme.md)

## PC端使用过程中部分问题解决（可参考）

#### 🤔如果您在pc端使用的时候出现问题，可以先参考以下方面，如果仍未解决，可以在群里交流~

* 不支持Win7
* 不支持Mac(未来或许会实现)
* 遇到问题四大法宝
  * 首先要删除app/Database/Msg文件夹
  * 重启微信
  * 重启exe程序
  * 重启电脑
  * 换电脑
如果您在运行可执行程序的时候出现闪退的现象，请右击软件使用管理员权限运行。

[查看详细教程](https://memotrace.cn/doc/)

# 🏆致谢

<details>

* PC微信工具:[https://github.com/xaoyaoo/PyWxDump](https://github.com/xaoyaoo/PyWxDump)
* PyQt组件库:[https://github.com/PyQt5/CustomWidgets](https://github.com/PyQt5/CustomWidgets)
* 得力小助手:[ChatGPT](https://chat.openai.com/)

</details>

---
> \[!IMPORTANT]
> 
> 声明：该项目有且仅有一个目的：“留痕”——我的数据我做主，前提是“我的数据”其次才是“我做主”，禁止任何人以任何形式将其用于任何非法用途，对于使用该程序所造成的任何后果，所有创作者不承担任何责任🙄<br>
> 该软件不能找回删除的聊天记录，任何企图篡改微信聊天数据的想法都是无稽之谈。<br>
> 本项目所有功能均建立在”前言“的基础之上，基于该项目的所有开发者均不能接受任何有悖于”前言“的功能需求，违者后果自负。<br>
> 如果该项目侵犯了您或您产品的任何权益，请联系我删除<br>
> 软件贩子勿扰，违规违法勿扰，二次开发请务必遵守开源协议

[![Star History Chart](https://api.star-history.com/svg?repos=LC044/WeChatMsg&type=Date)](https://star-history.com/?utm_source=bestxtools.com#LC044/WeChatMsg&Date)

# 🤝贡献者

<a href="https://github.com/lc044/wechatmsg/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=lc044/wechatmsg" />
</a>

## 赞助者名单

感谢以下赞助者的慷慨支持：

- [STDquantum](https://github.com/STDquantum)
- [xuanli](https://github.com/xuanli)
- [无名路人](https://github.com/wumingluren)
- [时鹏亮](https://shipengliang.com)

# 🎄温馨提示

如果您在使用该软件的过程中

* 发现新的bug
* 有新的功能诉求
* 操作比较繁琐
* 觉得UI不够美观
* 等其他给您造成困扰的地方

请提起[issue](https://github.com/LC044/WeChatMsg/issues)，我将尽快为您解决问题

如果您是一名开发者，有新的想法或建议，欢迎[fork](https://github.com/LC044/WeChatMsg/forks)
该项目并发起[PR](https://github.com/LC044/WeChatMsg/pulls)，我将把您的名字写入贡献者名单中

# 联系方式

如果您遇到了问题，可以添加QQ群寻求帮助，由于精力有限，不能回答所有问题，所以还请您仔细阅读文档之后再考虑是否入群

## 加群方式

1. 关注官方公众号，回复：联系方式
2. QQ扫码入群

后续更新将会在公众号同步发布
<div>
  <img src="https://blog.lc044.love/static/img/b8df8c594a4cabaa0a62025767a3cfd9.weixin.webp">
</div>

## AI交流

欢迎对“前言”中AI感兴趣的加入QQ群（不负责任何答疑），让我们一起探讨新技术，钻研新方案，将科技的力量融入生活，打造出一个真正具有情感的个人AI

<div>
  <img src="doc/images/ai_qq.jpg" height="200">
</div>

# License

WeChatMsg is licensed under [MIT](./LICENSE).

Copyright © 2022-2024 by SiYuan.
