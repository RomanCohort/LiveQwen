$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Speech
$culture=[Globalization.CultureInfo]::GetCultureInfo('zh-CN')
$engine=[System.Speech.Recognition.SpeechRecognitionEngine]::new($culture)
$format=[System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000,16,1)
$stopWords=[string[]]('停','停下','停一下','等一下','等一等','等等','等会儿','先停一下','别说了','先别说','不是','不对','打住','暂停','我想说','让我说','慢着')
$acks=[string[]]('嗯','嗯嗯','嗯哼','啊','哦','哦哦','对','对对','对对对','是','是的','好','好的','好吧','行','没错','明白','知道了','哈哈','哈哈哈','是啊','原来如此','你继续','继续说')
$builder=[System.Speech.Recognition.GrammarBuilder]::new()
$builder.Culture=$culture
$builder.Append([System.Speech.Recognition.Choices]::new([string[]]($stopWords+$acks)))
$engine.LoadGrammar([System.Speech.Recognition.Grammar]::new($builder))
function Measure-Intent([byte[]]$pcm) {
    $mem=[IO.MemoryStream]::new($pcm)
    try {
        $engine.SetInputToAudioStream($mem,$format)
        $r=$engine.Recognize()
        if ($r) {return $r}
    } finally {
        $engine.SetInputToNull()
        $mem.Dispose()
    }
}
# One bounded 16 kHz mono clip per line. Only a class leaves the process.
[void](Measure-Intent ([byte[]]::new(16000)))
[Console]::WriteLine('ready')
while ($null -ne ($line=[Console]::ReadLine())) {
    $pcm=[Convert]::FromBase64String($line)
    $result=Measure-Intent ($pcm + [byte[]]::new(6400))
    $label='unknown'
    if ($result -and $result.Confidence -ge 0.90) {
        if ($stopWords -contains $result.Text) { $label='stop' }
        elseif ($acks -contains $result.Text) { $label='ack' }
    }
    [Console]::WriteLine($label)
}
$engine.Dispose()
