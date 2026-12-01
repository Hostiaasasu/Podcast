import React from 'react';
import {Composition} from 'remotion';
import {Clip} from './Clip.jsx';

const defaults = {
  video: 'video.mp4', fps: 30, width: 1080, height: 1920, durationInFrames: 90,
  words: [], keywords: [], title: null, fontFile: null, logo: null, logoPosition: 'top-right',
  brand: {
    colors: {primary: '#C8333F', text: '#FFFFFF', accent: '#FFD166', dark: '#1B1F24'},
    font: 'Archivo',
    subtitles: {style: 'box', max_words: 4, uppercase: false, size_pct: 4.4, position: 'lower', highlight: 'accent', outline: true},
  },
};

export const Root = () => (
  <Composition
    id="Clip"
    component={Clip}
    width={defaults.width}
    height={defaults.height}
    fps={defaults.fps}
    durationInFrames={defaults.durationInFrames}
    defaultProps={defaults}
    calculateMetadata={({props}) => ({
      width: props.width, height: props.height, fps: props.fps, durationInFrames: props.durationInFrames,
    })}
  />
);
