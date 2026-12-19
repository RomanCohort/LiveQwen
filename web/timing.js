// Split one voice turn into local capture time and post-submit time to first speech.
export function createTiming(output){
  let active=null
  return {
    start(spokenAt){
      active={voiceStart:spokenAt||performance.now(),endAt:0,firstAudioAt:0}
      output.hidden=true
      output.textContent=''
    },
    cancel(){active=null},
    submitted(){if(active)active.endAt=performance.now()},
    audioStarted(){
      if(!active||!active.endAt)return
      active.firstAudioAt=performance.now()
      const record=(active.endAt-active.voiceStart)/1000
      const submitted=(active.firstAudioAt-active.endAt)/1000
      output.textContent=`已录音 ${record.toFixed(1)} 秒 · 提交到首段语音 ${submitted.toFixed(1)} 秒`
      output.hidden=false
      active=null
    },
    clear(){active=null;output.hidden=true;output.textContent=''}
  }
}
