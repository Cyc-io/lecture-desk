(({op, id, index, speed}) => {
  const key = Symbol.for('lectureDesk.audio')
  let state = window[key]
  const fail = error => ({error})
  if (op === 'probe') {
    const v = [...document.querySelectorAll('video')].filter(v => v.currentSrc || v.src || v.srcObject)[index]
    if (!v) return {supported: false, hasVideo: false}
    return {
      hasVideo: true,
      supported: typeof v.captureStream === 'function',
      busy: Boolean(state && state.id !== id),
      currentTime: v.currentTime,
      duration: Number.isFinite(v.duration) ? v.duration : 0,
      ended: v.ended,
      paused: v.paused,
      muted: v.muted || !v.volume,
      rate: v.playbackRate,
      ready: v.readyState,
    }
  }
  if (op === 'reserve') {
    const v = [...document.querySelectorAll('video')].filter(v => v.currentSrc || v.src || v.srcObject)[index]
    if (!v || v.ended) return fail('请先打开尚未播完的录播课')
    if (state && state.id !== id) return fail('此播放器已有任务，请先停止')
    if (!v.captureStream) return fail('浏览器不支持独立采集，请使用单课模式')
    v.pause()
    state = window[key] = {id, v, chunks: [], last: Date.now(), queued: true}
    state.dispose = () => {
      clearInterval(state.timer)
      if (state.finish) v.removeEventListener('ended', state.finish)
      state.node?.disconnect()
      state.source?.disconnect()
      state.stream?.getTracks().forEach(track => track.stop())
      state.ctx?.close().catch(() => {})
      if (window[key] === state) delete window[key]
    }
    state.timer = setInterval(() => {
      if (Date.now() - state.last > 20000) state.dispose()
    }, 5000)
    return {ok:true}
  }
  if (!state || state.id !== id) return fail('播放器页面已切换，请重新添加课程')
  const {v} = state
  state.last = Date.now()
  if (op === 'close') {
    state.dispose()
    return {ok:true}
  }
  if (!v.isConnected) return fail('播放器已被替换，请重新添加课程')
  if (op === 'start') {
    try {
      state.queued = false
      state.stream = v.captureStream()
      state.track = state.stream.getAudioTracks()[0]
      if (!state.track) throw Error()
      state.ctx = new AudioContext({sampleRate:16000})
      state.source = state.ctx.createMediaStreamSource(new MediaStream([state.track]))
      // Consume mono PCM locally. The output buffer stays silent to avoid an echo.
      const node = state.node = state.ctx.createScriptProcessor(2048, 1, 1)
      node.onaudioprocess = e => {
        if (state.chunks.length >= 96) { state.overflow = true; return }
        const samples = e.inputBuffer.getChannelData(0)
        const pcm = Int16Array.from(samples, x => Math.max(-32768, Math.min(32767, x * 32768)))
        state.chunks.push(btoa(String.fromCharCode(...new Uint8Array(pcm.buffer))))
      }
      state.source.connect(node)
      node.connect(state.ctx.destination)

      v.addEventListener('ended', state.finish = () => { state.ended = true }, {once:true})
    } catch {
      state.dispose()
      return fail('此播放器未提供可独立采集的音轨，请改用单课系统录音')
    }
  }
  if (op === 'pause') v.pause()
  if (speed && (op === 'start' || op === 'rate')) {
    try { v.playbackRate = speed } catch {}
  }
  if (op === 'start' || op === 'resume') {
    state.ctx?.resume().catch(() => { state.blocked = true })
    v.play().catch(() => { state.blocked = true })
  }
  if (state.blocked) return fail('播放器不允许自动播放，请在课程页手动播放后重试')
  if (state.overflow) return fail('音频缓冲区已满，请降低并发数')
  if (!state.ended && !v.ended && state.track?.readyState === 'ended') return fail('课程音轨已断开')
  return {currentTime:v.currentTime, duration:Number.isFinite(v.duration) ? v.duration : 0,
          ended:state.ended || v.ended, paused:v.paused, muted:v.muted || !v.volume,
          rate:v.playbackRate, ready:v.readyState, network:v.networkState, seeking:v.seeking,
          decoded:v.getVideoPlaybackQuality?.().totalVideoFrames ?? v.webkitDecodedFrameCount ?? null,
          sampleRate:state.ctx?.sampleRate || 0, chunks:state.chunks.splice(0)}
})(__ARGS__)
