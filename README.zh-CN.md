# ttyx · AI Agent 终端会话管理器

[English](README.md) · [官网](https://ttyd.ink/?lang=zh) · [使用文档](https://ttyd.ink/docs?lang=zh) · [自部署指南](deploy/README.md)

**随时随地查看 AI Agent 的工作进度。** 在电脑上启动 Codex、Claude Code 或其他命令行 Agent。离开电脑后，用手机浏览器打开同一个会话，查看实时输出、回复提问，或者直接接手终端。

ttyx 通过 tmux 在主机上保持会话运行。开启远程访问后，主机会主动连接中继，使用 ttyd 将终端画面和输入传递给浏览器。网页默认跟随浏览器语言，首页和文档也可以手动切换中英文。

[![在手机上回复终端提示](assets/demo/ttyx-zh.jpg)](https://ttyd.ink/?lang=zh&ref=github#demo)

## 安装和使用

运行 Agent 的主机目前**仅支持 macOS**，兼容 Apple Silicon 和 Intel。远程访问端可以是手机、平板或电脑上的现代浏览器。

在主机的终端里执行[官方安装脚本](https://ttyd.ink/install)。

```bash
curl -fsSL https://ttyd.ink/install | bash
```

在单独的本地标签页执行 `ttyx work -r`，手机扫码即可连接。只需观看时用 `ttyx work -r --read-only`，Mac 会拒绝远程输入。用 `--writable` 换回可写链接，`-q` 可隐藏二维码。保持主机唤醒，妥善保管二维码和地址。

默认检查 Bash、tmux、ttyd、qrencode 和 Python。将上面命令末尾的 `bash` 换为 `bash -s -- --extras` 即可选装命令行工具和 tmux 插件。只有显式添加 `--share-install` 才上报安装完成事件。用 `ttyx stats off` 可关闭托管中继使用统计。[隐私与统计](https://ttyd.ink/docs?lang=zh#privacy)

也可以从源码安装。

```bash
git clone https://github.com/xbsura/ttyx.git
cd ttyx
./install.sh
```

```bash
ttyx work        # 新建或恢复本地会话
ttyx -ls         # 查看会话
ttyx work -r     # 为 work 开启远程访问，打印会话和聚合链接
```

在会话内启动你常用的 Agent。安装器会把配置放在 `~/.ttyx`，新打开的 Bash 和 Zsh 窗口自动支持 Tab 补全。用 `ttyx terminals` 查看本机可用的终端，需要安装所有缺少的第三方终端时再运行 `ttyx terminals -i`。从旧版升级会保留 `cc-term` 兼容命令和已有配置。

## 远程访问

[ttyd.ink](https://ttyd.ink/?lang=zh) 提供中继、浏览器会话列表、安装包和帮助文档。主机需要保持唤醒和联网，无需在家庭路由器上设置入站端口转发。

- **会话链接**直接进入指定会话。**聚合链接**可在多个远程会话间切换。
- 在已经开启远程访问的会话内运行 `ttyx -r` 可以再看一次链接。重新执行 `ttyx work -r` 会替换链接并断开已有访问者。
- 在 tmux 外单独执行 `ttyx -r` 会为所有非私有会话开启远程访问。

```sh
ttyx work -r -u alex -p -   # 隐藏输入密码，避免写入命令历史
ttyx -f work                # 只刷新 work 的链接
ttyx -f                     # 空格多选，回车刷新，Esc 取消
ttyx -f user                # 只刷新用户聚合链接
```

浏览器会在连接终端前验证会话的用户名和密码。也可以用 `-p PASSWORD` 直接传入密码，但明文可能出现在命令历史和进程列表中。刷新会话链接会断开该链接上的访问者，使旧地址和浏览器授权失效，保留本地会话与原密码。聚合页仍可查看新链接，若聚合链接也已泄露，请单独刷新它。如果会话就叫 `user`，请用 `ttyx -f -- user`。

> [!WARNING]
> 请像保护密码一样保护这两种链接。访问者可以以本机用户的身份执行命令。请勿将链接放进截图、公开日志或 GitHub Issue。参阅[远程访问设置](https://ttyd.ink/docs?lang=zh#remote)了解密码保护。运行 `ttyx -server -stop` 可关闭本机所有远程访问，保留本地会话。

![浏览器中的会话列表与示例 Token 用量趋势](assets/ttyx-sessions.png)

图中选中的会话运行了 `ttyx token --days 7`，用量为演示数据。

## 官网套餐

| 套餐 | 月价 | 每台 Mac 本地会话 | 远程访问 |
| --- | ---: | ---: | ---: |
| 免费版 | US$0 | 99 | 5 个会话 |
| Pro | US$2.99 | 99 | 99 个会话 |

本地会话可离线使用，免费版无需登录。登录同一账号的 Mac 共享远程访问额度。多个浏览器打开同一个会话只占一个远程访问名额。

- `ttyx plan` 查看账号、本地和远程用量。
- `ttyx upgrade` 未登录时先打开浏览器登录，再进入 Stripe 结账。**TTYX Subscription** 每月收取 2.99 美元，自动续费直至取消。
- `ttyx billing` 查看发票、修改付款方式或取消订阅。退出登录不会取消订阅或关闭已有的远程链接。
- 换机时请使用原来的通行密钥登录。详见[账号与设备管理](https://ttyd.ink/docs?lang=zh#account)。

## 自部署私有中继

准备一台装有 Docker Engine 和 Compose 的 Linux 服务器。把独立域名直接解析到服务器，允许 TCP 80 和 443 用于 HTTPS。不要向公网开放 9999 端口。将以下示例替换为你的域名和主机、访问设备的可信公网出口地址，或使用专用 VPN 出口。

```bash
git clone https://github.com/xbsura/ttyx.git
cd ttyx/deploy/relay
cat > .env <<'EOF'
TTYX_DOMAIN=relay.example.com
TTYX_ALLOWED_IPS="203.0.113.10/32 198.51.100.42/32"
EOF
docker compose config --quiet
docker compose up -d
docker compose ps
```

待中继状态为 healthy 且 Caddy 取得证书后，在允许访问的 Mac 上执行以下命令，确认返回 `ttyx relay`，再从同样受信任的网络打开打印出的链接。

```bash
curl -fsS https://relay.example.com/
CC_PROXY_HOST=relay.example.com CC_PROXY_PORT=443 ttyx work -r
```

这些变量只对本次调用生效。私有中继仅适合同一信任组，请勿将所有来源加入允许列表。自部署无需购买官网订阅。详见[部署与运维](deploy/README.md)。

## 常用命令

| 命令 | 用途 |
| --- | --- |
| `ttyx -delete work` | 结束会话并停用对应的远程访问 |
| `ttyx save`、`ttyx show`、`ttyx recover` | 保存、查看或恢复窗口和窗格布局 |
| `ttyx token`、`ttyx token --days 7` | 今天的用量或近七天的每日明细和折线图 |
| `ttyx token --days 7 --json` | 导出精确的分项统计 |
| `ttyx login`、`ttyx whoami`、`ttyx logout` | 登录、查看账号或退出登录 |
| `ttyx devices`、`ttyx devices --revoke ID` | 查看设备或让指定设备退出账号 |
| `ttyx -h`、`ttyx -hh` | 查看简明帮助或详细帮助 |

[用量报告](https://ttyd.ink/docs?lang=zh#tokens)在本地读取 Codex、Claude Code 和 Pi 的日志，分开统计新输入、输出、缓存读取和缓存写入。统计结果仅覆盖已记录的数据。

## 许可证

Copyright © 2026 xbsura。ttyx 使用 [MIT 许可证](LICENSE)，允许商业使用、修改、分发和再授权。分发软件副本或其重要部分时须保留版权声明和许可声明。软件按原样提供，不附带担保。完整条款和责任限制见 [LICENSE](LICENSE)。第三方组件保留各自的许可证。
