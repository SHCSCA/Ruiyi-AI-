# 锐一 AI 广告智能运营工作台

[单店 V5 交互原型](https://ruiyi.shcai.top/)使用内置演示数据。

## 验证和部署

在仓库根目录运行 `python scripts/check_prototype.py prototype/index.html` 检查 HTML 和内联 JavaScript，需要 Python 3 和 Node.js。

GitHub Actions 检查针对 `main` 的推送和拉取请求。服务器上的 `ruiyi-prototype.timer` 每分钟检查 `main`，只在该提交的推送检查通过后发布 `prototype/index.html`。服务器使用专用系统账号，直接读取公开仓库。Nginx 从 `/www/wwwroot/ruiyi.shcai.top` 提供 HTTPS 页面。

发布日志可用 `journalctl -u ruiyi-prototype.service` 查看。已发布的提交、检查运行编号和文件摘要记录在 `/var/lib/ruiyi-prototype/deployment.json`。
