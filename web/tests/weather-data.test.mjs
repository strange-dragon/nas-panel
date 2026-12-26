import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

let server, readWeatherCard, WeatherCard, MOCK;

before(async () => {
  server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  ({ readWeatherCard } = await server.ssrLoadModule('/src/weather-data.ts'));
  ({ WeatherCard } = await server.ssrLoadModule('/src/widgets.tsx'));
  ({ MOCK } = await server.ssrLoadModule('/src/config.ts'));
});
after(async () => { await server?.close(); });

const render = (raw, source) => renderToStaticMarkup(React.createElement(WeatherCard, { raw, source }));

test('the actual weather card renders the existing mock and genuine zero or negative readings', () => {
  assert.deepEqual(readWeatherCard(MOCK.weather), MOCK.weather);
  const mock = render(MOCK.weather);
  assert.match(mock, /Shenzhen, CN/);
  assert.match(mock, />27°</);
  assert.match(mock, />72%</);
  assert.match(mock, /未来一周/);
  assert.equal((mock.match(/class="nas-w-day"/g) || []).length, 7);

  const cold = { ...MOCK.weather, temp: 0, high: 0, low: -4, humidity: 0, aqi: 0 };
  assert.equal(readWeatherCard(cold).aqi, 0);
  const html = render(cold);
  assert.match(html, />0°</);
  assert.match(html, />-4°</);
  assert.match(html, />0%</);
});

test('partial readings and malformed forecast rows do not fabricate metrics or break the card', () => {
  const partial = {
    city: 'Fixture', humidity: null, aqi: {}, temp: null, cond: ['cloud'], high: '16', low: false,
    forecast: [null, { day: '周一', hi: null, lo: -3 }, { day: '周二', cond: '—' },
      { day: '周三', cond: '晴', hi: 0, lo: null }, { lo: 2 }, { day: 42 }, null,
      { day: '超出七天范围', hi: 99 }],
  };
  assert.deepEqual(readWeatherCard(partial), {
    city: 'Fixture', temp: null, cond: null, humidity: null, aqi: null, high: null, low: null, updated: null,
    forecast: [{ day: '周一', cond: null, hi: null, lo: -3 }, { day: '周三', cond: '晴', hi: 0, lo: null }],
  });
  const html = render(partial);
  assert.match(html, /Fixture/);
  assert.match(html, />—</);
  assert.match(html, /-3°/);
  assert.match(html, /0°/);
  assert.doesNotMatch(html, /null%|undefined|>°|>%|>16°|NaN|更新于|周二|超出七天范围/);
});

test('empty weather data remains unavailable and current-only payload has no empty forecast section', () => {
  for (const value of [null, [], 'unavailable', { city: 'Fixture', updated: '09:30', cond: '—', humidity: 101 }]) {
    assert.equal(readWeatherCard(value), null);
  }
  assert.match(render(null, { state: 'disabled', last_success: null }), /天气未启用/);
  assert.match(render({ city: 'Only configuration' }), /没有天气数据/);
  const html = render({ temp: -1, forecast: 'none' });
  assert.match(html, />-1°</);
  assert.doesNotMatch(html, /未来一周/);
});

test('server UTC observation is shown in the browser local time', () => {
  const prior=process.env.TZ;
  try {
    process.env.TZ='Asia/Shanghai';
    const html=render({temp:12,updated:'12:30',updated_at:Date.parse('2026-12-26T12:30:00Z')/1000});
    assert.match(html,/更新于 20:30/);
    assert.doesNotMatch(html,/更新于 12:30/);
  } finally {if(prior===undefined)delete process.env.TZ;else process.env.TZ=prior;}
});
