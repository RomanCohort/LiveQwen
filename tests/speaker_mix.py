"""Replay synthetic Huihui and the project's synthetic mansui QA clip locally."""
from pathlib import Path
import subprocess
import sys
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from speaker import embed
from voices import prepare

def segment(path):
    data=subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-ar','16000','-ac','1','-f','s16le','-'])
    signal=np.frombuffer(data,'<i2')
    start=max(0,int(np.argmax(abs(signal)>550))-100)
    voice=signal[start:start+(14336 if path.name=='9.wav' else 10752)].astype(float)
    return voice/voice.std()

if __name__=='__main__':
    directory=prepare()
    ref,owner,other=map(segment,[directory/'9.wav',directory/'8.wav',directory.parent/'voice-check-post.wav'])
    samples=[ref,owner,other,other+.3*owner,other+owner,owner+.3*other]
    vectors=np.array([embed(np.clip(y*3000,-32768,32767).astype('<i2').tobytes()) for y in samples])
    scores=vectors@vectors[0]
    print('ref, owner, echo, other louder, equal, owner louder',scores.round(3))
    assert (scores>=.40).tolist()==[True,True,False,False,False,True]
