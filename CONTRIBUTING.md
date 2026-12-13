# 参与贡献（Contributing）

感谢你关注 **Lecture Desk**！欢迎通过 Issue、文档改进或 Pull Request 参与共建。

## 贡献红线与安全规范

1. **严禁提交个人数据或敏感凭据**：切勿提交 `data/`、`.env`、`config.json`、API Key、学校登录 Cookie/票据、真实课程音频/视频/PPT 或模型权重（`.onnx`）。
2. **仅限合法授权个人学习用途**：不接受任何抓包、绕过 DRM、逆向校园内部接口、破解认证或批量爬取他人课程的代码。
3. **不擅自变更许可证**：本项目采用 `AGPL-3.0-or-later`，提交 PR 即表示你同意以相同许可贡献你的原创代码。

## 本地开发环境准备（Windows 10/11）

1. 安装 **64 位 Python 3.12** 与 **Node.js 24**。
2. 克隆仓库后安装依赖：
   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt pyinstaller
   npm ci
   ```
3. 运行本地控制台：
   ```powershell
   .\.venv\Scripts\python.exe -X utf8 launcher.py
   ```

## 提交前必须通过的验证

请仅使用本地合成素材与 Mock 接口运行测试（不依赖真实付费 API 或真实课程视频）：

```powershell
git diff --check
.\.venv\Scripts\python.exe -m compileall -q replay_companion tests launcher.py smoke.py pack.py
node --check web/app.js
node --check replay_companion/player_audio.js
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -p "test_*.py" -v
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests/intelligence -v
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests/library -v
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests/exporters -v
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests/diagnostics -v
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests/downloads -v
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests/security -v
.\.venv\Scripts\python.exe -X utf8 smoke.py
```

## 提交信息规范

建议使用 Conventional Commits（如 `feat(slides): ...`、`fix(library): ...`、`docs(release): ...`、`test(courseware): ...`），单次 PR 尽量聚焦一个明确目标。
