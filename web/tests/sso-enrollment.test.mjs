import assert from 'node:assert/strict';
import {test} from 'node:test';
import React from 'react';
import {renderToStaticMarkup as render} from 'react-dom/server';
import {createServer} from 'vite';

test('service center: independent desired and running states; uncertain/mismatched/rejected and admin-only behavior', async t=>{
  const s=await createServer({server:{middlewareMode:true,hmr:false},appType:'custom'});t.after(()=>s.close());
  const {EnrollmentRow,validEnrollment,GlobalMaintenanceNotice,SharedRuntimeNotice}=await s.ssrLoadModule('/src/sso-enrollment.tsx');
  const {ServiceCenter}=await s.ssrLoadModule('/src/services.tsx');
  for(const role of ['member','admin']){
    const html=render(React.createElement(ServiceCenter,{user:{id:'123',username:'user',role,groups:[]}}));
    assert.equal(html.includes('应用单点登录接入'),role==='admin');
  }
  const r={candidate_id:'1'.repeat(32),label:'合成音乐',adapter_id:'webmusic',revision:1,groups:['admin'],
    allowed_groups:['admin','family'],required_groups:['admin'],state:'staged',active:'unknown',service_available:true,last_proposal:null};
  const markup=over=>render(React.createElement(EnrollmentRow,{row:{...r,...over},userId:'123',delivery:true,done:()=>{}}));
  const props=v=>({mode:'stage_only',delivery_available:true,items:[v]});
  assert.ok(validEnrollment(props(r)));
  for(const invalid of [{...r,active:'activated'},{...r,revision:true},{...r,required_groups:[]},{...r,last_proposal:{state:'active'} }]){
    assert.equal(validEnrollment(props(invalid)),false);
  }
  assert.match(markup({}),/期望配置：已暂存/);
  assert.match(markup({}),/实际运行：无法确认运行授权/);
  assert.match(markup({}),/申请退役<\/button>/);
  assert.doesNotMatch(markup({service_available:false}),/申请退役<\/button>/);
  const last={request_id:'f'.repeat(32),state:'uncertain',verb:'create',groups:['admin'],expected_revision:0};
  assert.match(markup({last_proposal:last}),/结果不明，需由宿主核对/);
  assert.doesNotMatch(markup({last_proposal:last}),/<fieldset/);
  assert.match(markup({last_proposal:{...last,state:'candidate_not_applied',code:'ok',revision:1},active:'active'}),/宿主已暂存，尚未应用/);
  assert.match(markup({last_proposal:{...last,state:'rejected',code:'group_scope',revision:1}}),/宿主已拒绝（组别超出范围）/);
  assert.doesNotMatch(markup({state:'retired'}),/<fieldset/);
  const retired={state:'retired',groups:[],auto_apply:'retired_closed',active:'unknown',allow_reenroll:true};
  assert.match(markup(retired),/申请重新接入<\/button>/);
  for(const bad of [{allow_reenroll:false},{active:'active'},{service_available:false},{auto_apply:'applying'}])
    assert.doesNotMatch(markup({...retired,...bad}),/申请重新接入<\/button>/);
  assert.match(markup({service_available:false,service_match:'review_required'}),/等待宿主重新审核/);
  assert.match(markup({service_available:false,service_match:'missing'}),/同名或重新发现的服务不会继承/);
  assert.equal(validEnrollment(props({...r,service_match:'missing'})),false);
  assert.equal(validEnrollment(props({...r,allow_reenroll:'yes'})),false);
  assert.doesNotMatch(markup({adapter_id:'qbittorrent'}),/family/);
  assert.match(markup({state:'available',revision:0,groups:[]}),/申请接入<\/button>/);
  assert.ok(validEnrollment(props({...r,auto_apply:'applied'})));
  assert.equal(validEnrollment(props({...r,auto_apply:'open'})),false);
  assert.match(markup({auto_apply:'applied',active:'active'}),/本次运行授权已验证/);
  assert.doesNotMatch(markup({auto_apply:'applying'}),/<fieldset/);
  assert.doesNotMatch(markup({auto_apply:'blocked'}),/<fieldset/);
  assert.match(markup({auto_apply:'admission_unconfirmed',service_available:false}),/申请退役<\/button>/);
  assert.doesNotMatch(markup({auto_apply:'admission_unconfirmed',service_available:false}),/申请更改授权组<\/button>/);
  assert.match(markup({auto_apply:'retired_closed',state:'retired'}),/受管入口已关闭（503）/);
  const dual={mode:'stage_only',delivery_available:true,maintenance_scope:'all_managed_routes',
    items:[{...r,auto_apply:'applying'},{...r,candidate_id:'2'.repeat(32),adapter_id:'qbittorrent',auto_apply:'applying'}]};
  assert.ok(validEnrollment(dual));
  assert.equal(validEnrollment({...dual,items:dual.items.slice(0,1)}),false);
  assert.equal(validEnrollment({...dual,maintenance_scope:'arbitrary'}),false);
  assert.equal(validEnrollment({...dual,items:[r,dual.items[1]]}),false);
  const notice=render(React.createElement(GlobalMaintenanceNotice,{scope:'all_managed_routes'}));
  assert.match(notice,/短暂关闭全部受管入口/);
  assert.match(notice,/不会清除已有的个人账号绑定/);
  assert.match(notice,/退役也不会停止或删除应用/);
  assert.equal(render(React.createElement(GlobalMaintenanceNotice,{})),'');
  assert.match(notice,/两项受管入口都可能失去授权/);
  assert.equal(validEnrollment({...dual,items:[dual.items[0],{...dual.items[1],adapter_id:'webmusic'}]}),false);
  const summary=items=>render(React.createElement(SharedRuntimeNotice,{view:{...dual,items}}));
  const blockedRows=[{...dual.items[0],auto_apply:'blocked',active:'unknown',application_observation:{state:'healthy',freshness:'recent'}},
    {...dual.items[1],auto_apply:'blocked',active:'unknown',application_observation:{state:'unhealthy',freshness:'historical'}}];
  const status=summary(blockedRows);
  assert.match(status,/role="alert"/);
  assert.match(status,/已确认运行授权 0\/2/);
  assert.match(status,/webMusic：运行授权未确认；应用探测：探测通过（最近 2 分钟内）/);
  assert.match(status,/qBittorrent：运行授权未确认；应用探测：探测未通过（历史记录（超过 2 分钟））/);
  assert.match(status,/不能据此恢复自动登录/);
  assert.doesNotMatch(status,/<button|<a |<form/);
  assert.equal(summary(dual.items.map(row=>({...row,auto_apply:'applied',active:'active'}))),'');
  assert.equal(summary(dual.items.map(row=>({...row,state:'retired',auto_apply:'retired_closed'}))),'');
  assert.match(summary(dual.items),/role="status"/);
  assert.equal(render(React.createElement(SharedRuntimeNotice,{view:{...dual,maintenance_scope:undefined}})),'');

  const detail=(over,props={})=>render(React.createElement(EnrollmentRow,{row:{...r,...over},userId:'123',
    delivery:true,done:()=>{},globalMaintenance:true,...props})).match(/<details[^>]*>[\s\S]*?<\/details>/)?.[0]??'';
  const observation={state:'healthy',freshness:'recent'};
  assert.ok(validEnrollment(props({...r,application_observation:observation})));
  for(const invalid of [{...observation,raw_error:'private'}, {state:'healthy',freshness:'unknown'}, {state:'unknown',freshness:'recent'}])
    assert.equal(validEnrollment(props({...r,application_observation:invalid})),false);
  assert.equal(validEnrollment(props({...r,service_available:false,application_observation:observation})),false);
  const healthyBlocked=markup({auto_apply:'blocked',application_observation:observation});
  assert.match(healthyBlocked,/探测通过/);
  assert.match(healthyBlocked,/仅为最近一次服务检测，不代表入口已授权/);
  assert.doesNotMatch(healthyBlocked,/<fieldset/);
  assert.match(markup({application_observation:{...observation,freshness:'historical'}}),/历史记录（超过 2 分钟）/);
  assert.equal(detail({auto_apply:'applied',active:'active'}),'');
  const blocked=detail({label:'secret-label',groups:['secret-group'],auto_apply:'blocked',last_proposal:last});
  assert.match(blocked,/dual_role_changed/);
  assert.match(blocked,/不是授权申请/);
  assert.match(blocked,/<textarea[^>]*readonly/i);
  assert.match(blocked,/两项受管入口共用授权/);
  assert.match(blocked,new RegExp(r.candidate_id));assert.match(blocked,new RegExp(last.request_id));
  assert.doesNotMatch(blocked,/secret-label|secret-group|<button|<a |<form/);
  assert.match(detail({auto_apply:'blocked'},{recheck:()=>{}}),/<button type="button"[^>]*>重新核对宿主状态（只读）/);
  assert.doesNotMatch(detail({auto_apply:'blocked'},{globalMaintenance:false}),/dual_role_changed|两项受管入口/);
  assert.match(detail({service_available:false,service_match:'review_required'}),/比对原实例的目标地址、账号模式和访问范围/);
  assert.match(detail({service_available:false,service_match:'missing'}),/新发现的实例必须由宿主单独审核/);
  assert.match(detail({auto_apply:'admission_unconfirmed'}),/不要把暂存记录当作已生效/);
  assert.match(detail({auto_apply:'disabled'}),/反复保存不会启用/);
  assert.match(detail({...retired,allow_reenroll:false}),/该实例是否获准重新接入/);
  assert.match(detail({}, {delivery:false}),/投递目录挂载和权限/);

});
