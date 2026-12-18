import React from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import './styles.css';

// 演示图片可用备用 seed；认证的本地封面由组件显示本地图标。
let fb = 0;
document.addEventListener('error', (e) => {
  const el = e.target as HTMLElement;
  if (el && el.tagName === 'IMG' && !(el as HTMLImageElement).dataset.fb &&
      !(el as HTMLImageElement).dataset.localCover) {
    (el as HTMLImageElement).dataset.fb = '1';
    (el as HTMLImageElement).src = 'https://picsum.photos/seed/nas' + (++fb) + '/900/600';
  }
}, true);

const loading = document.getElementById('LOADING');
if (loading) loading.remove();

const root = document.getElementById('root');
if (root) createRoot(root).render(<App />);
