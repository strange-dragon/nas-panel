import test from 'node:test';
import assert from 'node:assert/strict';
import {watchVisible} from '../src/visible-transfer-poll.ts';

test('visible polls serialize, suspend on hide/close and reject superseded late reads',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const doc=new EventTarget();doc.visibilityState='hidden';
  const jobs=[],published=[],errors=[];
  const tick=async()=>{await Promise.resolve();await Promise.resolve();await Promise.resolve();};
  const state=v=>{doc.visibilityState=v;doc.dispatchEvent(new Event('visibilitychange'));};
  const stop=watchVisible(doc,signal=>new Promise((resolve,reject)=>jobs.push({signal,resolve,reject})),
    v=>published.push(v),()=>errors.push(true),()=>{},10_000);
  assert.equal(jobs.length,0);state('visible');assert.equal(jobs.length,1);
  t.mock.timers.tick(99_000);assert.equal(jobs.length,1);
  jobs[0].resolve('page1');await tick();t.mock.timers.tick(10_000);assert.equal(jobs.length,2);
  state('hidden');assert.ok(jobs[1].signal.aborted);t.mock.timers.tick(99_000);assert.equal(jobs.length,2);
  state('visible');jobs[1].resolve('stale previous account');jobs[2].resolve('page2');await tick();
  t.mock.timers.tick(10_000);assert.equal(jobs.length,4);stop();assert.ok(jobs[3].signal.aborted);
  jobs[3].reject(Error('late failure'));await tick();state('visible');t.mock.timers.tick(99_000);
  assert.deepEqual(published,['page1','page2']);assert.equal(jobs.length,4);assert.deepEqual(errors,[]);
});
