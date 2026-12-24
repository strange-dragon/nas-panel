import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('unbound film, music and game cards cannot use the last remaining instance after selection loss', async (t) => {
  const key = Symbol.for('nas-panel:selection-test');
  const virtual = '\0selection-live';
  const server = await createServer({server:{middlewareMode:true, hmr:false},
    optimizeDeps:{noDiscovery:true,include:[]},appType:'custom',plugins:[{name:'selection-fixtures',enforce:'pre',
      resolveId(source, importer) { if(source === './store' && /\/(widgets|business-data)\.tsx$/.test(importer||'')) return virtual; },
      load(id) { if(id === virtual) return "export {LiveOwnerContext, useMode} from '/src/store.ts'; export const useLive=k=>globalThis[Symbol.for('nas-panel:selection-test')]?.[k];"; }
    }]});
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'window');
  t.after(async () => { delete globalThis[key]; if(previous) Object.defineProperty(globalThis,'window',previous); else delete globalThis.window; await server.close(); });
  const {BusinessScope, serviceSelectionKey} = await server.ssrLoadModule('/src/business-data.tsx');
  const {LiveOwnerContext} = await server.ssrLoadModule('/src/store.ts');
  const {WIDGETS} = await server.ssrLoadModule('/src/widgets.tsx');
  const stored = new Map();
  Object.defineProperty(globalThis,'window',{value:{localStorage:{getItem:k=>stored.get(k)??null}},configurable:true});
  for(const [view,widget,adapter,cap,marker,content] of [
    ['media','posters','jellyfin','media-grid','B_FILM',{recent:[{id:'1',title:'B_FILM'}],recent_state:'ready'}],
    ['music','musicPlayer','webmusic','now-playing','打开音乐服务',{now_state:'ready'}],
    ['games','gameLibrary','es-de','game-library','B_GAME',{library:[{id:'1',title:'B_GAME',platform:'snes'}]}],
  ]) {
    const selectable = serviceSelectionKey('owner',view);
    const b = {id:'B',name:'Remaining',revision:1,url:'https://b.example.test',state:'healthy',adapter_id:adapter,...content};
    globalThis[key] = {[view]:{instances:[b]}, services:[{id:'B',adapter_id:adapter,widgets:[cap]}]};
    const render = (page=view,owner='owner',pin) => renderToStaticMarkup(React.createElement(LiveOwnerContext.Provider,{value:owner},
      React.createElement(BusinessScope,{view:page},React.createElement(WIDGETS[widget],{group:{kind:'widget',widget,view,serviceInstanceId:pin}}))));
    assert.ok(render().includes(marker),view+' first-use sole service');
    stored.set(selectable,'A');
    const lost=render();
    assert.ok(lost.includes('之前选择的服务已不可用'),view);
    assert.ok(!lost.includes(marker)&&!lost.includes('https://b.example.test'),view+' cannot open B or control its player');
    assert.ok(!render('home').includes(marker),view+' home must honor unavailable selection');
    assert.ok(render(view,'other-owner').includes(marker),view+' selections are not shared across accounts');
    assert.ok(render(view,'owner','B').includes(marker),view+' an explicit card binding remains independent');
    stored.set(selectable,'B');
    assert.ok(render().includes(marker),view+' explicitly selecting available B restores operations');
    globalThis[key][view].instances = [];
    assert.ok(render().includes('之前选择的服务已不可用'),view+' no choices');
    stored.clear();
  }
});
