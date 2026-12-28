import React, { useEffect, useState } from 'react';

const day = new Intl.DateTimeFormat('zh-CN', { year:'numeric', month:'long', day:'numeric', weekday:'long' });
const time = new Intl.DateTimeFormat('zh-CN', { hour:'2-digit', minute:'2-digit', hourCycle:'h23' });
export function formatPanelClock(date: Date) { return { day: day.format(date), time: time.format(date) }; }

export function LocalClock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const update = () => {
      clearTimeout(timer);
      if (document.hidden) return;
      const current = new Date();
      setNow(current);
      timer = setTimeout(update, 60000 - current.getTime() % 60000);
    };
    update(); document.addEventListener('visibilitychange',update);
    return () => { clearTimeout(timer); document.removeEventListener('visibilitychange',update); };
  }, []);
  const value = formatPanelClock(now);
  return <div className="nas-clock px-4 pb-4"><time dateTime={now.toISOString()} className="block">
    <span className="block font-mono text-4xl font-medium tabular-nums text-slate-100">{value.time}</span>
    <span className="mt-2 block text-sm text-slate-300">{value.day}</span>
  </time><span className="text-[11px] text-slate-500">当前设备时间</span></div>;
}
