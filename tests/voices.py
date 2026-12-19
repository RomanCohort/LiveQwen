"""Portable fixture generator for the opt-in call integration test on this Windows host."""
import base64
import subprocess
import wave
from array import array
from pathlib import Path

BASE=Path(__file__).resolve().parents[1]
SENTENCES=[
 "你好呀，今天心情怎么样？","我有点困了，讲一句有趣的话吧。","你喜欢什么颜色？","我们聊聊音乐吧。",
 "你能推荐一种茶吗？","晚上好，菜菜。","我今天走了一万步。","一加一等于几？",
 "请用一句话介绍自己。","能听见我说话吗？","给我讲一个很短的故事。","要不要一起看看窗外？",
 "你会做蛋糕吗？","今天过得好快。","蓝天上飘着一朵白云。","猜猜我现在在想什么？",
 "请帮我想一个小猫的名字。","今天也要早点睡。","你知道人工智能是什么吗？","用一句话形容夏天吧。",
 "我有点累，陪我聊会儿吧。","零点五加零点五是多少？","中午吃点什么好呢？","你喜欢听什么样的歌？",
 "明天八点半我要出门。","我想从头开始学英语。","再陪我说一句话吧。","我最喜欢的水果是草莓。",
 "谢谢你今天陪我聊天。","晚安，祝你有个好梦。",
 "菜菜，给我比个耶吧。","我想学 Python，你觉得第一步该做什么？",
 "今天下午我去公园散步，路边有一只睡得很香的小猫，你猜它是什么颜色的？",
 "我今天参加了一场 online meeting，能帮我把这两个英文单词翻成中文吗？"
]


def prepare():
    path=BASE/".runtime/fixtures"
    path.mkdir(exist_ok=True,parents=True)
    script=r"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Speech
$s=New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice('Microsoft Huihui Desktop')
$s.Rate=1
$fmt=[System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000,
 [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
 [System.Speech.AudioFormat.AudioChannel]::Mono)
"""
    for i,text in enumerate(SENTENCES):
        f=path/(str(i)+'.wav')
        if f.exists():
            continue
        script+="$s.SetOutputToWaveFile([IO.Path]::GetFullPath('"+f.name+"'),$fmt)\n"
        script+="$s.Speak('"+text.replace("'","''")+"')\n$s.SetOutputToNull()\n"
    script+="$s.Dispose()\n"
    encoded=base64.b64encode(script.encode('utf-16-le')).decode()
    subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-EncodedCommand',encoded],
                   check=True,cwd=path,timeout=120,creationflags=subprocess.CREATE_NO_WINDOW)
    return path


def timing(f):
    with wave.open(str(f)) as wf:
        assert wf.getframerate()==16000 and wf.getnchannels()==1
        samples=array('h', wf.readframes(wf.getnframes()))
    activity=[i for i in range(0,len(samples)-160,160) if max(map(abs,samples[i:i+160]))>460]
    return activity[0]/16, activity[-1]/16+10


if __name__=="__main__":
    files = list(prepare().glob('*.wav'))
    print(len(files),[timing(f) for f in files[:4]])
