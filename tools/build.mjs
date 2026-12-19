import {build} from 'esbuild'
import {copyFile, mkdir, readdir} from 'node:fs/promises'
import {fileURLToPath} from 'node:url'
process.chdir(fileURLToPath(new URL('..',import.meta.url)))
await mkdir('public/audio',{recursive:true})
await build({
 entryPoints:{call:'web/main.js',meeting:'web/meeting.js'},bundle:true,minify:true,format:'esm',platform:'browser',
 target:'es2022',outdir:'public',legalComments:'eof'
})
for (const f of await readdir('web')) {
 if (/\.(html|css|svg)$/.test(f)) await copyFile('web/'+f,'public/'+f)
}
for(const f of ['silero_vad_v5.onnx','vad.worklet.bundle.min.js']){
 await copyFile('node_modules/@ricky0123/vad-web/dist/'+f,'public/audio/'+f)
}
for(const f of ['ort-wasm-simd-threaded.wasm','ort-wasm-simd-threaded.mjs']){
 await copyFile('node_modules/onnxruntime-web/dist/'+f,'public/audio/'+f)
}
console.log('本地通话页面已生成')
