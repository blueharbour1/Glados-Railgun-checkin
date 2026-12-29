# Railgun 每日签到

在 GitHub Actions 上为 [Railgun](https://railgun.info/console) 签到。脚本先读取[积分记录](https://railgun.info/console/points)，当天已签到就跳过。提交后会回查当天记录，只有查到记录才显示成功。

计划时间为北京时间 **01:23** 和 **12:23**。第二次用于补签，实际启动时间取决于 [GitHub Actions 队列](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)。不需要电脑持续开机。

## 配置和验证

1. 在浏览器登录 Railgun，打开[积分页](https://railgun.info/console/points)。按 F12 打开「网络 / Network」，刷新页面并筛选 `points`。
2. 选择 `https://railgun.info/api/user/points`，复制「请求标头 / Request Headers」中的 `Cookie` 值。保留整行，包括分号分隔的各字段。多账号时每个账号单独一行。
3. 在自己的 GitHub 仓库打开 **Settings → Secrets and variables → Actions → New repository secret**。名称填 `RAILGUN_COOKIES`，将复制的内容粘到 Secret 并保存。若设置页返回 404，请在同一浏览器确认已登录仓库所有者账号，并从仓库首页进入 Settings。
4. 在 **Actions → Railgun 每日签到 → Run workflow** 选择默认分支 `master` 并运行。如果是新 fork，请先在 Actions 页面启用工作流。
5. 在本次运行的 Summary 中查看结果。出现「签到成功，已复核」或「今日已签到」都表示站点已确认当天签到。凭据过期时，在 Actions Secrets 更新同名密钥，然后重新运行。

Cookie 能用于登录账号。只把它保存在自己的仓库密钥中，勿粘贴在聊天、Issue、日志或代码里。工作流仅使用 `RAILGUN_COOKIES`，所有签到请求只发送到 `https://railgun.info`，禁止跟随重定向。

## 可选密钥

| 名称 | 用途 |
| --- | --- |
| `PUSHDEER_SENDKEY` | 定时运行后通过 [PushDeer](https://www.pushdeer.com/official.html) 接收签到结果、积分和剩余天数。沿用原密钥，只发送 Railgun 报告。手动运行时可勾选发送报告，默认关闭。 |
| `RAILGUN_EXCHANGE_PLAN` | 默认关闭。可填 `plan100`、`plan200` 或 `plan500`。仅在本次新增签到、积分足够、站点列出的方案价格一致时兑换一次。旧版兑换设置不会自动沿用。 |

## 运行和排查

- 公开日志和摘要只记录账号序号及任务结果。单个账号失败不会阻断其余账号，任一失败会使本次运行标红。
- 网络异常时仅重试查询。签到提交超时后会先回查，避免多次提交。出现「未查到今日记录」时可查看积分页，再手动运行。
- 签到任务只读仓库。保留原有的定时任务保活功能，独立作业仅有 Actions 写权限，不接收账号密钥。
- 本地使用 Python 3.10 或更新版本，无第三方依赖。执行 `python -m unittest -v` 可离线测试。已安全配置环境变量 `RAILGUN_COOKIES` 时，执行 `python checkin.py` 会实际签到。

本项目基于 [Devilstore/Glados-Railgun-checkin](https://github.com/Devilstore/Glados-Railgun-checkin) 的 fork 改写，保留原项目的 [GPL-3.0 许可证](LICENSE)。
