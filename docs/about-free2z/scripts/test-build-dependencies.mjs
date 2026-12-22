import assert from 'node:assert/strict';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { pathToFileURL } from 'node:url';
import { runInNewContext } from 'node:vm';

const require = createRequire(import.meta.url);

test('Docusaurus worker protocol is supported by its patched Tinypool', async () => {
  const core = createRequire(require.resolve('@docusaurus/core/package.json'));
  const { default: Tinypool } = await import(pathToFileURL(core.resolve('tinypool')).href);
  const directory = await mkdtemp(join(tmpdir(), 'free2z-docs-worker-'));
  let pool;
  try {
    const filename = join(directory, 'worker.cjs');
    await writeFile(filename, `module.exports.default = (task) => ({
      task,
      workerId: process.__tinypool_state__.workerId,
      params: require('node:worker_threads').workerData[1].params,
    });`);
    pool = new Tinypool({
      filename,
      minThreads: 1,
      maxThreads: 1,
      concurrentTasksPerWorker: 1,
      runtime: 'worker_threads',
      isolateWorkers: false,
      workerData: { params: { site: 'synthetic-docs' } },
    });
    const result = await pool.run({ pathnames: ['/'] });
    assert.ok(result.workerId);
    assert.deepEqual(result.task, { pathnames: ['/'] });
    assert.deepEqual(result.params, { site: 'synthetic-docs' });
  } finally {
    await pool?.destroy();
    await rm(directory, { recursive: true, force: true });
  }
});

for (const parent of ['copy-webpack-plugin', 'css-minimizer-webpack-plugin']) {
  test(`${parent} can require its patched serializer without changing serialized values`, () => {
    const parentRequire = createRequire(require.resolve(parent));
    const serialize = parentRequire('serialize-javascript');
    const value = { text: '</script><script>synthetic</script>', pattern: /free2z/i };
    const encoded = serialize(value);
    assert.doesNotMatch(encoded, /<\/script/i);
    const restored = runInNewContext(`(${encoded})`);
    assert.equal(restored.text, value.text);
    assert.equal(restored.pattern.source, value.pattern.source);
    assert.equal(restored.pattern.flags, value.pattern.flags);
  });
}

test('SockJS can use the patched UUID CommonJS v4 API', () => {
  const sockjs = createRequire(require.resolve('sockjs'));
  const uuid = sockjs('uuid');
  const id = uuid.v4();
  assert.equal(uuid.validate(id), true);
  assert.equal(uuid.version(id), 4);
});

test('qs preserves nested parsing and encodes empty array keys', () => {
  const qs = require('qs');
  assert.deepEqual(qs.parse('filter%5Btag%5D=zcash&filter%5Btag%5D=privacy'), { filter: { tag: ['zcash', 'privacy'] } });
  const encoded = qs.stringify({ 'x&admin=true': [] }, { allowEmptyArrays: true });
  assert.equal(encoded, 'x%26admin%3Dtrue[]');
  assert.deepEqual(qs.parse(encoded, { allowEmptyArrays: true }), { 'x&admin=true': [] });
});

test('patched selector parser preserves document selection and selector escaping', () => {
  const { load } = require('cheerio');
  const document = load('<main><p class="keep">selected</p><p>other</p></main>');
  assert.equal(document('main > p.keep:not([hidden])').text(), 'selected');
  const { parse, stringify } = require('css-what');
  const selector = '.scope\\{\\} body';
  assert.equal(stringify(parse(selector)), selector);
  const nested = ':not('.repeat(7000) + 'a' + ')'.repeat(7000);
  assert.equal(stringify(parse(nested)), nested);
});

test('patched parse5 keeps the blog feed HTML parser and serializer working', () => {
  const { load } = require('cheerio');
  const document = load('<table><tr><td>cell<p>open</table><template><i>kept</i></template><svg viewBox="0 0 1 1"><path d="M0 0"/></svg><p>a &amp; b<br>c</p>');
  assert.equal(
    document('body').html(),
    '<table><tbody><tr><td>cell<p>open</p></td></tr></tbody></table><template><i>kept</i></template><svg viewBox="0 0 1 1"><path d="M0 0"></path></svg><p>a &amp; b<br>c</p>',
  );
  assert.equal(document('td > p').text(), 'open');
  assert.equal(load('<li>1<li>2', null, false).html(), '<li>1</li><li>2</li>');
});
