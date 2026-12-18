# 云课堂 MP4 独立下载与离线解析

工作台可勾选「仅下载 MP4」。以下步骤用于从源码独立运行下载工具。

## 本地使用

1. 从 Lecture Desk 打开专用浏览器，登录并打开获准保存的课程，等播放器显示时长。无需持续播放。
2. 双击 `download-course.cmd`，选择主画面或其他画面的序号，回车。
3. 完成后在 `%USERPROFILE%\Downloads\LectureDesk` 找到 MP4，从控制台选择本地 MP4 导入。导入后按已有流程生成笔记。多路视频的分辨率和静音状态不能证明哪路是 PPT。
4. 同一视频重复下载不会覆盖已有文件。正常失败会清理临时文件。强制结束进程可能留下 .part，确认没有任务正在写入后再处理。

命令行可用 `python -m replay_companion.offline_video --profile <专用浏览器目录>` 列出画面，添加 `--choose` 交互选择或 `--key <24位标识>` 保存。可用 `--output` 覆盖本地保存目录。

## 集成约定

- `tracks(browser, tab_id)` 复用 BrowserManager.resolve 和 CDPClient.player 的只读探测。仅向前端返回 `[t.public() for t in tracks(...)]`，不要序列化 Track 本身或返回来源地址。发现流程不操作播放状态。
- 调用 `fetch_selected(browser, tab_id, key, folder, progress=callback, cancelled=event.is_set)`。目录由后端选择。入参不接受原始媒体 URL，下载前按标识重新核对播放器。回调收到已下载字节和总字节。
- 后台下载和本地导入应响应任务取消。仅下载 MP4 时保留原视频，不调用付费 API。
- 仅允许保存获授权的媒体。拒绝重定向，不向其他主机传递身份信息。校验失败时提示原因。
- 在发布文件前校验体积、文件头、时长及首尾解码。首尾校验无法证明每帧均可解码。
- 本地测试用 `python -m unittest discover -s tests -p test_offline_video.py -v` 和 `python smoke.py`。使用合成 MP4 及模拟传输，真实课程不得加入测试仓库。
