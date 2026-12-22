import React from 'react';
import {authAdvice} from './auth-strategy';
export function AuthStrategyHint({adapter,version,confirmedProduct}:{adapter:string;version?:unknown;confirmedProduct?:unknown}){
  const a=authAdvice(adapter,version,confirmedProduct);
  return <section className="rounded-xl border border-slate-700 bg-slate-950/40 p-3 text-xs" aria-label="推荐认证方式">
    <p className="font-semibold text-slate-200">推荐：{a.title}</p>
    <p className="mt-1 text-slate-400">{a.note}</p>
    <p className="mt-1 text-amber-300">能力建议 · 未验证免二次登录</p>
  </section>;
}
