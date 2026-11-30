// Usage : node render.mjs <props.json> <sortie.mp4> <dossier-public> [crf]
// Écrit des lignes « PROGRESS 0.42 » sur la sortie standard (lues par PodStudio).
import {bundle} from '@remotion/bundler';
import {renderMedia, selectComposition} from '@remotion/renderer';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const [propsPath, outPath, publicDir, crfArg] = process.argv.slice(2);
const inputProps = JSON.parse(fs.readFileSync(propsPath, 'utf8'));
const bundleDir = path.join(here, 'build');
const stamp = path.join(bundleDir, '.stamp');
const srcStamp = String(Math.max(...fs.readdirSync(path.join(here, 'src')).map((f) => fs.statSync(path.join(here, 'src', f)).mtimeMs)));

const log = (p) => process.stdout.write(`PROGRESS ${p.toFixed(4)}\n`);

if (!fs.existsSync(stamp) || fs.readFileSync(stamp, 'utf8') !== srcStamp) {
  fs.rmSync(bundleDir, {recursive: true, force: true});
  await bundle({entryPoint: path.join(here, 'src', 'index.jsx'), outDir: bundleDir, onProgress: (p) => log(p / 100 * 0.1)});
  fs.writeFileSync(stamp, srcStamp);
}
// les fichiers de ce rendu (vidéo, police, logo) sont exposés via le dossier « public » du bundle
const pub = path.join(bundleDir, 'public');
fs.rmSync(pub, {recursive: true, force: true});
fs.mkdirSync(pub, {recursive: true});
for (const f of fs.readdirSync(publicDir)) {
  // lien physique (instantané) ; le serveur de Remotion refuse les liens symboliques sortant du dossier
  const src = fs.realpathSync(path.join(publicDir, f));
  try { fs.linkSync(src, path.join(pub, f)); } catch { fs.copyFileSync(src, path.join(pub, f)); }
}
const browserExecutable = process.env.PODSTUDIO_CHROME || null;
const composition = await selectComposition({serveUrl: bundleDir, id: 'Clip', inputProps, browserExecutable});
await renderMedia({
  composition, serveUrl: bundleDir, codec: 'h264', outputLocation: outPath, inputProps, browserExecutable,
  crf: Number(crfArg || 16), pixelFormat: 'yuv420p', audioBitrate: '256k', x264Preset: 'medium',
  concurrency: Math.max(1, Math.floor(os.cpus().length / 2)),
  chromiumOptions: process.env.REMOTION_GL ? {gl: process.env.REMOTION_GL} : {},
  onProgress: ({progress}) => log(0.1 + progress * 0.9),
});
process.stdout.write('DONE\n');
