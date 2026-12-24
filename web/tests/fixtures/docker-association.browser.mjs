async function run() {
  function assert(ok, stage) { if (!ok) throw Error(stage); }
  async function waitFor(find, stage) {
    const start = performance.now();
    while (performance.now() - start < 9000) {
      const value = find();
      if (value) return value;
      await new Promise(resolve => setTimeout(resolve, 35));
    }
    throw Error(stage);
  }
  const panel = () => document.querySelector('[aria-label="Docker 自动关联"]');
  const control = text => [...panel().querySelectorAll('button')].find(button => button.textContent === text);
  const row = name => [...panel().querySelectorAll('article')].find(el => el.querySelector('strong')?.textContent === name);
  const choice = name => [...panel().querySelectorAll('label')].find(label => label.textContent === name)?.querySelector('input');
  const reads = name => panel()?.textContent.includes(name);
  const progress = async () => (await fetch('/__docker_test_state')).json();

  await waitFor(panel, 'real Service Center with Docker association did not mount');
  await waitFor(() => reads('根据已知镜像与已发布的应用端口'), 'missing opt-in label guidance');
  control('查找可关联服务').click();
  await waitFor(() => choice('Fixture missing'), 'Docker candidates were not shown');
  // Image recognition is deliberately distinct from matching an application
  // port: a known image with a nonstandard WebUI port needs human review.
  const candidateRow = name => choice(name)?.closest('label')?.parentElement;
  assert(candidateRow('Fixture music')?.textContent.includes('镜像识别 · webmusic'), 'no source badge for inferred service');
  assert(candidateRow('Fixture music')?.textContent.includes('尚未测试连通性'), 'inferred endpoint lacks verification guidance');
  const uncertain = candidateRow('Fixture nonstandard qB');
  assert(uncertain?.textContent.includes('镜像识别 · qbittorrent'), 'unknown qB WebUI port lost its image hint');
  assert(uncertain.textContent.includes('无法确定 WebUI 端口') && uncertain.textContent.includes('不要填写 BT 端口') &&
    uncertain.querySelector('[aria-label="Fixture nonstandard qB：服务端地址"]')?.value === '' &&
    !choice('Fixture nonstandard qB').checked, 'unverified qB port was implied or selected');
  assert(control('生成关联草稿').disabled, 'preview allowed without selection');
  choice('Fixture missing').click();
  control('生成关联草稿').click();
  await waitFor(() => row('Fixture missing')?.textContent.includes('需补地址'), 'missing-address preview');
  assert(control('确认创建未关联服务').disabled, 'missing address allowed creation');
  const address = panel().querySelector('[aria-label="Fixture missing：服务端地址"]');
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(address, '  http://nas.example.test:9000  ');
  address.dispatchEvent(new Event('input', { bubbles: true }));
  await waitFor(() => !control('确认创建未关联服务'), 'editing address did not invalidate reviewed preview');
  assert(choice('Fixture missing').checked, 'editing address unexpectedly changed selection');
  control('生成关联草稿').click();
  await waitFor(() => row('Fixture missing')?.textContent.includes('可创建'), 'explicit override was not included in fresh preview');
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(address, '');
  address.dispatchEvent(new Event('input', { bubbles: true }));
  await waitFor(() => !control('确认创建未关联服务'), 'clearing address kept stale preview');
  choice('Fixture existing').click();
  choice('Fixture music').click();
  control('生成关联草稿').click();
  await waitFor(() => row('Fixture existing')?.textContent.includes('已匹配') &&
    row('Fixture missing')?.textContent.includes('需补地址') &&
    row('Fixture music')?.textContent.includes('首页建议：music / music'), 'mixed preview rows and layout');
  assert(!control('确认创建未关联服务').disabled, 'valid candidate cannot be confirmed');
  let dialogs = 0;
  window.confirm = message => {
    assert(message.includes('不会保存或猜测任何凭据'), 'confirmation lacks scope notice');
    return ++dialogs === 2;
  };
  const before = await progress();
  assert(before.registers === 0 && before.services === 1, 'preview performed registration');
  control('确认创建未关联服务').click();
  assert(dialogs === 1 && (await progress()).registers === 0, 'cancelled confirmation performed registration');
  control('确认创建未关联服务').click();
  await waitFor(() => reads('关联结果') && row('Fixture music')?.textContent.includes('已创建') &&
    row('Fixture existing')?.textContent.includes('已关联，不重复创建') &&
    row('Fixture missing')?.textContent.includes('需补地址'), 'created / duplicate / unavailable-address results');
  await waitFor(() => [...document.querySelectorAll('a')].some(a =>
    a.textContent === 'Fixture music' && a.getAttribute('href') === 'https://nas.example.test:7654'), 'registration did not refresh visible service list');
  assert((await progress()).services === 2, 'duplicate or missing-address records were created');

  const previousChoice = choice('Fixture music');
  control('查找可关联服务').click();
  const refreshedChoice = await waitFor(() => {
    const next = choice('Fixture music');
    return next && next !== previousChoice && !next.disabled && next;
  }, 'second association scan');
  assert(!refreshedChoice.checked, 'a fresh scan should reset candidate selection');
  refreshedChoice.click();
  const previewAgain = await waitFor(() => {
    const next = control('生成关联草稿');
    return next && !next.disabled && next;
  }, 'selected repeat candidate did not enable preview');
  previewAgain.click();
  await waitFor(() => row('Fixture music')?.textContent.includes('已匹配'), 'registered candidate not matched on repeat');
  assert(control('确认创建未关联服务').disabled, 'repeat registration allowed');

  control('查找可关联服务').click();
  await waitFor(() => reads('Docker fixture unavailable'), 'failed scan status missing');
  assert(!choice('Fixture music') && !control('生成关联草稿'), 'stale candidates were actionable after failure');
  control('查找可关联服务').click();
  await waitFor(() => reads('没有找到可关联的运行中服务'), 'successful empty scan looked unstarted');
  assert(!panel().querySelector('[role="alert"]'), 'empty scan shown as error');

  location.hash = '#home';
  const home = await waitFor(() => document.querySelector('[data-group-id="apps"]'), 'homepage service card did not mount');
  await waitFor(() => [...home.querySelectorAll('a')].some(a =>
    a.textContent.trim().includes('Fixture music') && a.getAttribute('href') === 'https://nas.example.test:7654'),
    'new service did not reach live home entry');
  const beforeSetup = await (await fetch('/api/panel')).json();
  const source = beforeSetup.music.instances.find(item => item.id === 'music');
  assert(source?.state === 'credentials_required' && !source.now, 'registration alone granted music access');
  // Simulate the separate credential setup in this synthetic UI fixture.
  assert((await fetch('/__docker_test_enable_music', { method: 'POST' })).ok, 'music fixture setup failed');
  location.hash = '#music';
  await waitFor(() => document.querySelector('select[aria-label="服务实例"]')?.value === 'music',
    'the sole associated source was not selected');
  await waitFor(() => document.querySelector('[data-group-id="mu-player"]')?.textContent
    .includes('Track from associated Docker service'),
    'associated service playback data not shown');
  await waitFor(() => document.querySelector('[data-group-id="mu-queue"]')?.textContent
    .includes('Next from associated Docker service'), 'associated service queue not shown');
  assert((await progress()).registers === 1, 'unexpected duplicate registration request');
}
try {
  await run();
  await fetch('/__docker_test_result', { method: 'POST', body: 'passed' });
} catch (error) {
  await fetch('/__docker_test_result', { method: 'POST', body: error.message || String(error) });
}
