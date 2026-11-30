// Capture-quality guidance only: these measurements are not pronunciation scores.
export function signalMetrics(samples) {
  let squares=0,peak=0;
  for(const sample of samples){squares+=sample*sample;peak=Math.max(peak,Math.abs(sample));}
  const rms=samples.length?Math.sqrt(squares/samples.length):0;
  return {peak,rms,peakDb:peak>0?20*Math.log10(peak):-Infinity,rmsDb:rms>0?20*Math.log10(rms):-Infinity};
}

export function startLevelMeter(stream,onLevel) {
  const Context=globalThis.AudioContext||globalThis.webkitAudioContext;
  if (!Context) return ()=>{};
  let context,frame,source;
  try {
    context=new Context();
    context.resume().catch(()=>{});
    source=context.createMediaStreamSource(stream);
    const analyser=context.createAnalyser();
    analyser.fftSize=1024;
    source.connect(analyser);
    const samples=new Float32Array(analyser.fftSize);
    const tick=()=>{
      analyser.getFloatTimeDomainData(samples);
      onLevel(signalMetrics(samples));
      frame=requestAnimationFrame(tick);
    };
    tick();
  } catch {
    source?.disconnect();
    context?.close().catch(()=>{});
    return ()=>{};
  }
  let stopped=false;
  return ()=>{if(stopped)return;stopped=true;cancelAnimationFrame(frame);source.disconnect();context.close().catch(()=>{});};
}

export async function recordedLevel(blob) {
  const Context=globalThis.AudioContext||globalThis.webkitAudioContext;
  if(!Context) return '已保存，请试听确认音量；本浏览器不支持音量测量。';
  let context;
  try {
    context=new Context();
    const audio=await context.decodeAudioData(await blob.arrayBuffer());
    let peak=0;
    for(let i=0;i<audio.numberOfChannels;i++) peak=Math.max(peak,signalMetrics(audio.getChannelData(i)).peak);
    const db=peak>0?20*Math.log10(peak):-Infinity;
    const measurement=`时长 ${audio.duration.toFixed(1)} 秒，峰值 ${Number.isFinite(db)?db.toFixed(0):'−∞'} dBFS`;
    if(db < -45) return `${measurement}。录音接近静音，请检查麦克风或输入设备，建议重录。`;
    if(db < -30) return `${measurement}。音量偏小，建议靠近麦克风后重录。`;
    return `${measurement}。请试听是否清晰、完整，再确认上传。`;
  } catch {
    return '已保存，请试听确认；本浏览器无法解码该格式，未测量音量。';
  } finally {if(context) await context.close().catch(()=>{});}
}
