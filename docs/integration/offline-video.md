# 云课堂 MP4 独立下载与离线解析

这是供合并的独立模块，未接入主界面或打包白名单。无需新依赖。

## 本地使用

1. 从 Lecture Desk 打开专用浏览器，登录并打开获准保存的课程，等播放器显示时长。无需持续播放。
2. 双击 `download-course.cmd`，选择主画面或其他画面的序号，回车。脚本优先使用当前仓库的虚拟环境，在独立工作树中也可以复用主仓库的环境和浏览器配置。
3. 完成后在 `%USERPROFILE%\Downloads\LectureDesk` 找到 MP4，从控制台选择本地 MP4 导入。导入后按已有流程生成笔记。多路视频的分辨率和静音状态不能证明哪路是 PPT。
4. 同一视频重复下载不会覆盖已有文件。正常失败会清理临时文件。强制结束进程可能留下 .part，确认没有任务正在写入后再处理。

命令行可用 `python -m replay_companion.offline_video --profile <专用浏览器目录>` 列出画面，添加 `--choose` 交互选择或 `--key <24位标识>` 保存。可用 `--output` 覆盖本地保存目录。

## 集成约定

- `tracks(browser, tab_id)` 复用 BrowserManager.resolve 和 CDPClient.player 的只读探测。仅向前端返回 `[t.public() for t in tracks(...)]`，不要序列化 Track 本身或返回来源地址。发现流程不操作播放状态。
- 调用 `fetch_selected(browser, tab_id, key, folder, progress=callback, cancelled=event.is_set)`。目录由后端选择。入参不接受原始媒体 URL，下载前按标识重新核对播放器。回调收到已下载字节和总字节。
- `fetch_and_import(browser, tab_id, key, folder, engine, course, preset, state, cancelled=...)` 是与集成基线兼容的同步适配函数。由后台任务在导入互斥锁内调用，返回已有 import_video 的 session。取消仅覆盖下载和导入前，现有 import_video 内部未实现中途取消。原视频保留。集成后另行接入任务队列和本地 ASR，禁止默认调用付费 API。
- 当前只允许已验证的学校媒体主机、HTTPS 7001 端口和无查询串的 MP4。禁止重定向和传递身份凭据。服务需支持 HTTP 206 和一致的 ETag 或 Last-Modified。单文件上限沿用 video.LIMIT。超时、缺失音轨、非 MP4、权限不足或不兼容时可让用户选择录制模式。不要放宽通用直链检查。
- 每次最多三个分段请求，按顺序写入，瞬时传输异常重试当前段。校验体积、文件头、时长及首尾解码后才发布文件。暂不支持跨进程续传。完整性校验不等同于对媒体所有帧逐帧解码。
- 本地测试用 `python -m unittest discover -s tests -p test_offline_video.py -v` 和 `python smoke.py`。使用合成 MP4 及模拟传输，真实课程不得加入测试仓库。
