import React, {useEffect, useMemo, useState} from 'react';
import {AbsoluteFill, Img, OffthreadVideo, delayRender, continueRender, interpolate, spring, staticFile,
  useCurrentFrame, useVideoConfig} from 'remotion';
import {loadFont} from '@remotion/fonts';

// ---- regroupement des mots (même règle que les sous-titres ffmpeg)
const groupWords = (words, maxWords, maxGap = 0.55) => {
  const groups = [];
  let cur = [];
  for (const w of words) {
    if (cur.length && (cur.length >= maxWords || w.start - cur[cur.length - 1].end > maxGap || /[.!?…]$/.test(cur[cur.length - 1].w))) {
      groups.push(cur);
      cur = [];
    }
    cur.push(w);
  }
  if (cur.length) groups.push(cur);
  return groups;
};

const normW = (s) => s.toLowerCase().replace(/^[\W_]+|[\W_]+$/g, '');

const Captions = ({words, brand, fontFamily, keywords = []}) => {
  const frame = useCurrentFrame();
  const {fps, width, height} = useVideoConfig();
  const st = brand.subtitles;
  const col = brand.colors;
  const t = frame / fps;
  const groups = useMemo(() => groupWords(words, st.max_words), [words, st.max_words]);
  const g = groups.find((gr, i) => {
    const end = (groups[i + 1] ? Math.min(groups[i + 1][0].start, gr[gr.length - 1].end + 0.35) : gr[gr.length - 1].end + 0.35);
    return t >= gr[0].start && t < end;
  });
  if (!g) return null;
  const vertical = height > width;
  const size = Math.round(height * (st.size_pct / 100) * (vertical ? 1 : 1.15));
  const hi = st.highlight === 'primary' ? col.primary : col.accent;
  const enter = spring({frame: frame - Math.round(g[0].start * fps), fps, config: {damping: 14, stiffness: 180}, durationInFrames: 10});
  const pos = {lower: {bottom: height * (vertical ? 0.20 : 0.08)}, middle: {top: height * 0.5 - size}, top: {top: height * 0.18}}[st.position];
  const active = g.reduce((a, w, i) => (t >= w.start ? i : a), -1);
  return (
    <div style={{position: 'absolute', left: width * 0.06, right: width * 0.06, display: 'flex', justifyContent: 'center', ...pos,
      transform: `translateY(${(1 - enter) * 24}px) scale(${0.94 + 0.06 * enter})`, opacity: enter}}>
      <div style={{fontFamily, fontWeight: 900, fontSize: size, lineHeight: 1.18, textAlign: 'center', color: col.text,
        WebkitTextStroke: st.outline ? `${Math.max(2, size * 0.07)}px ${col.dark}` : 'none', paintOrder: 'stroke fill',
        textTransform: st.uppercase ? 'uppercase' : 'none'}}>
        {g.map((w, i) => {
          const isA = i === active;
          const pop = isA ? spring({frame: frame - Math.round(w.start * fps), fps, config: {damping: 10, stiffness: 260}, durationInFrames: 8}) : 1;
          const base = {display: 'inline-block', margin: '0 0.14em', transform: `scale(${isA ? 0.9 + 0.1 * pop + 0.04 : 1})`};
          const isKey = keywords.includes(normW(w.w));
          if (isKey) {        // mot clé de l'extrait : encadré en permanence (comme les Reels de marque)
            return <span key={i} style={{...base, background: col.primary, color: '#fff', borderRadius: size * 0.2, padding: `0 ${size * 0.16}px`,
              WebkitTextStroke: 'initial', boxShadow: '0 4px 18px rgba(0,0,0,.35)'}}>{w.w}</span>;
          }
          if (st.style === 'plain') return <span key={i} style={base}>{w.w}</span>;
          if (st.style === 'karaoke') {
            const p = interpolate(t, [w.start, w.end], [0, 100], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
            return <span key={i} style={{...base, backgroundImage: `linear-gradient(90deg, ${hi} ${p}%, ${col.text} ${p}%)`,
              WebkitBackgroundClip: 'text', WebkitTextFillColor: 'transparent', WebkitTextStroke: 'initial'}}>{w.w}</span>;
          }
          if (st.style === 'box' && isA) {   // mot actif encadré, comme les Reels de marque
            return <span key={i} style={{...base, background: col.primary, color: '#fff', borderRadius: size * 0.2, padding: `0 ${size * 0.16}px`,
              WebkitTextStroke: 'initial', boxShadow: '0 4px 18px rgba(0,0,0,.35)'}}>{w.w}</span>;
          }
          return <span key={i} style={{...base, color: isA ? hi : col.text}}>{w.w}</span>;
        })}
      </div>
    </div>
  );
};

const TitleCard = ({title, brand, fontFamily}) => {
  const frame = useCurrentFrame();
  const {fps, width, height} = useVideoConfig();
  if (!title || !title.text) return null;
  const inS = spring({frame: frame - Math.round(0.3 * fps), fps, config: {damping: 16, stiffness: 120}});
  const outS = spring({frame: frame - Math.round((title.seconds || 3.2) * fps), fps, config: {damping: 20, stiffness: 140}});
  const x = (1 - inS + outS) * -width * 0.7;
  const fs = Math.round(height * (height > width ? 0.032 : 0.05));
  return (
    <div style={{position: 'absolute', left: width * 0.05, top: height * (height > width ? 0.11 : 0.1), transform: `translateX(${x}px)`,
      fontFamily, fontWeight: 900}}>
      <div style={{background: brand.colors.primary, color: '#fff', fontSize: fs, padding: `${fs * 0.3}px ${fs * 0.6}px`, borderRadius: fs * 0.25,
        boxShadow: '0 8px 30px rgba(0,0,0,.35)', maxWidth: width * 0.8}}>{title.text}</div>
      {title.sub ? <div style={{background: '#fff', color: brand.colors.dark, fontSize: fs * 0.62, padding: `${fs * 0.2}px ${fs * 0.6}px`,
        borderRadius: fs * 0.2, marginTop: fs * 0.18, display: 'inline-block', fontWeight: 700}}>{title.sub}</div> : null}
    </div>
  );
};

export const Clip = ({video, words, title, fontFile, logo, logoPosition, brand, keywords}) => {
  const {width} = useVideoConfig();
  const [handle] = useState(() => (fontFile ? delayRender('police de la marque') : null));
  const family = 'PodBrand';
  useEffect(() => {
    if (!fontFile) return;
    loadFont({family, url: staticFile(fontFile), weight: '900'}).then(() => continueRender(handle)).catch(() => continueRender(handle));
  }, [fontFile, handle]);
  const fontFamily = fontFile ? `${family}, sans-serif` : `${brand.font}, Helvetica, Arial, sans-serif`;
  const lp = {'top-right': {top: width * 0.04, right: width * 0.04}, 'top-left': {top: width * 0.04, left: width * 0.04},
    'bottom-right': {bottom: width * 0.04, right: width * 0.04}}[logoPosition] || {top: 40, right: 40};
  return (
    <AbsoluteFill style={{backgroundColor: '#000'}}>
      <OffthreadVideo src={staticFile(video)} />
      {logo ? <Img src={staticFile(logo)} style={{position: 'absolute', width: width * 0.14, ...lp}} /> : null}
      <TitleCard title={title} brand={brand} fontFamily={fontFamily} />
      <Captions words={words} brand={brand} fontFamily={fontFamily} keywords={keywords || []} />
    </AbsoluteFill>
  );
};
