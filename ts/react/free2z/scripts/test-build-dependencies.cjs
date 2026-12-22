const { test } = require('node:test');
const assert = require('node:assert/strict');

test('Zod4 adapter preserves Formik validation and nested error paths', async () => {
  const { z } = require('zod');
  const { toFormikValidationSchema } = require('zod-formik-adapter');
  const schema = toFormikValidationSchema(z.object({ user: z.object({ password: z.string().min(8) }) }));
  await schema.validate({ user: { password: 'long-password' } });
  await assert.rejects(schema.validate({ user: { password: 'short' } }), (error) => {
    assert.equal(error.name, 'ValidationError');
    assert.equal(error.inner[0].path, 'user.password');
    return true;
  });
});

test('CommonJS SDK and bundler dependencies retain supported APIs', () => {
  const { v4, validate } = require('uuid');
  const serialize = require('serialize-javascript');
  const katex = require('katex');
  assert.equal(validate(v4()), true);
  assert.ok(!serialize({ value: '</script><script>alert(1)</script>' }).includes('</script>'));
  assert.match(katex.renderToString('x^2 + y^2'), /class="katex"/);
});

test('patched Axios preserves JSON transport and query parameters', async () => {
  const http = require('node:http');
  const axios = require('axios');
  const server = http.createServer(async (request, response) => {
    let body = '';
    for await (const part of request) body += part;
    response.setHeader('content-type', 'application/json');
    response.end(JSON.stringify({ url: request.url, value: JSON.parse(body) }));
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  try {
    const response = await axios.post(`http://127.0.0.1:${server.address().port}/fixture`, { amount: '1.25' }, { params: { page: 2 }, proxy: false });
    assert.deepEqual(response.data, { url: '/fixture?page=2', value: { amount: '1.25' } });
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

test('real development source endpoint validates Host before CRA middleware', { timeout: 30000 }, async () => {
  const { mkdtemp, writeFile, rm } = require('node:fs/promises');
  const { tmpdir } = require('node:os');
  const path = require('node:path');
  const http = require('node:http');
  const webpack = require('webpack');
  const DevServer = require('webpack-dev-server');
  const previous = process.env.NODE_ENV;
  process.env.NODE_ENV = 'development';
  const createConfig = require('react-scripts/config/webpackDevServer.config');
  const configure = require('../config-overrides').devServer(createConfig);
  const options = configure(undefined, undefined);
  if (previous === undefined) delete process.env.NODE_ENV;
  else process.env.NODE_ENV = previous;
  assert.equal(options.allowedHosts, 'auto', 'CRA no-proxy defaults must not disable validation');
  for (const present of [[], [{ name: 'host-header-check' }], [{ name: 'cross-origin-header-check' }]]) {
    assert.throws(() => options.setupMiddlewares(present, { stopCallback() {} }), /security guards are required/);
  }
  const directory = await mkdtemp(path.join(tmpdir(), 'free2z-classic-dev-'));
  let server;
  try {
    await writeFile(path.join(directory, 'fixture.js'), 'console.log("synthetic developer source");');
    const compiler = webpack({
      mode: 'development', context: directory, entry: './fixture.js',
      devtool: 'eval-source-map', output: { path: path.join(directory, 'output'), filename: 'bundle.js', publicPath: '/' },
      optimization: { moduleIds: 'named' }, infrastructureLogging: { level: 'none' },
    });
    const compiled = new Promise((resolve, reject) => {
      compiler.hooks.done.tap('free2z-security-test', (stats) => stats.hasErrors() ? reject(new Error(stats.toString())) : resolve());
      compiler.hooks.failed.tap('free2z-security-test', reject);
    });
    server = new DevServer({ ...options, host: '127.0.0.1', port: 0, client: false,
      hot: false, liveReload: false, webSocketServer: false, static: false,
      devMiddleware: { publicPath: '/', stats: 'none' } }, compiler);
    await server.start();
    await compiled;
    const port = server.server.address().port;
    function request(host, target) {
      return new Promise((resolve, reject) => {
        const req = http.get({ hostname: '127.0.0.1', port, path: target, headers: { Host: host } }, (response) => {
          let body = '';
          response.setEncoding('utf8');
          response.on('data', (chunk) => { body += chunk; });
          response.on('end', () => resolve({ status: response.statusCode, body }));
        });
        req.on('error', reject);
      });
    }
    const compilation = server.stats.compilation;
    const fixture = [...compilation.modules].find((module) => module.resource?.endsWith('/fixture.js'));
    assert.ok(fixture, 'webpack compiled the source fixture');
    const moduleId = compilation.chunkGraph.getModuleId(fixture);
    const endpoint = '/__get-internal-source?fileName=' + encodeURIComponent('webpack-internal:///' + moduleId);
    const blocked = await request('attacker.example', endpoint);
    assert.equal(blocked.status, 403);
    assert.equal(blocked.body, 'Invalid Host header');
    assert.ok(!blocked.body.includes('synthetic developer source'));
    const source = await request('localhost', endpoint);
    assert.equal(source.status, 200);
    assert.match(source.body, /synthetic developer source/);
    const bundle = await request('localhost', '/bundle.js');
    assert.equal(bundle.status, 200);
    assert.match(bundle.body, /synthetic developer source/);
  } finally {
    if (server) {
      if (typeof server.close === 'function') {
        const listener = server.server;
        assert.ok(listener, 'the real HTTP listener exists before shutdown');
        await new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
        assert.equal(listener.listening, false, 'CRA close callback stops the listening server');
      } else {
        await server.stop();
      }
    }
    await rm(directory, { recursive: true, force: true });
  }
});

test('qs preserves nested parsing and encodes empty array keys', () => {
  const qs = require('qs');
  assert.deepEqual(qs.parse('filter%5Btag%5D=zcash&filter%5Btag%5D=privacy'), { filter: { tag: ['zcash', 'privacy'] } });
  const encoded = qs.stringify({ 'x&admin=true': [] }, { allowEmptyArrays: true });
  assert.equal(encoded, 'x%26admin%3Dtrue[]');
  assert.deepEqual(qs.parse(encoded, { allowEmptyArrays: true }), { 'x&admin=true': [] });
});

test('patched glob supports real coverage, precache and cleanup consumers', async () => {
  const { mkdtemp, mkdir, writeFile, rm, access } = require('node:fs/promises');
  const { tmpdir } = require('node:os');
  const path = require('node:path');
  const { promisify } = require('node:util');
  const glob = require('glob');
  const directory = await mkdtemp(path.join(tmpdir(), 'classic-{a,b}-'));
  try {
    await mkdir(path.join(directory, 'nested'));
    for (const file of ['z.js', 'a.js', 'skip.js', '.hidden.js', 'nested/child.js']) {
      await writeFile(path.join(directory, file), 'console.log("fixture");');
    }
    const options = { cwd: directory, root: directory, ignore: ['/skip.js'], nodir: true };
    const expected = ['a.js', 'nested/child.js', 'z.js'];
    assert.deepEqual(glob.sync('**/*.js', options), expected);
    assert.deepEqual(await promisify(glob)('**/*.js', options), expected);
    await new Promise((resolve, reject) => glob('**/*.js', options, (error, files) => {
      try { assert.equal(error, null); assert.deepEqual(files, expected); resolve(); }
      catch (failure) { reject(failure); }
    }));
    assert.deepEqual(glob.sync('missing.js', { cwd: directory, nonull: true }), ['missing.js']);
    assert.deepEqual(glob.sync('nested', { cwd: directory, mark: true }), ['nested/']);
    assert.deepEqual(glob.sync('nested', { cwd: directory, nodir: true }), []);
    assert.equal(glob.hasMagic('{a,z}.js'), true);
    assert.throws(() => glob.sync(null), TypeError);
    await assert.rejects(promisify(glob)(null), TypeError);
    const TestExclude = require('test-exclude');
    const coverage = new TestExclude({ cwd: directory, exclude: ['skip.js'], extension: ['.js'] });
    assert.deepEqual((await coverage.glob()).sort(), coverage.globSync().sort());
    assert.ok((await coverage.glob()).includes('.hidden.js'));
    assert.ok(!(await coverage.glob()).includes('skip.js'));
    const { getManifest } = require('workbox-build');
    const manifest = await getManifest({ globDirectory: directory, globPatterns: ['**/*.js'], globIgnores: ['skip.js'] });
    assert.deepEqual(manifest.manifestEntries.map((item) => item.url).sort(), expected);
    assert.equal(manifest.warnings.length, 0);
    const rimraf = require('rimraf');
    await promisify(rimraf)(path.join(glob.escape(directory, { magicalBraces: true }), 'nested', '*.js'));
    await assert.rejects(access(path.join(directory, 'nested', 'child.js')));
    await access(path.join(directory, 'a.js'));
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test('patched CSS selector parser preserves SVG optimization and escaped selectors', () => {
  const { parse, stringify } = require('css-what');
  const selector = '.scope\\{\\} body';
  assert.equal(stringify(parse(selector)), selector);
  const nested = ':not('.repeat(7000) + 'a' + ')'.repeat(7000);
  assert.equal(stringify(parse(nested)), nested);
  const { optimize } = require('svgo');
  const result = optimize('<svg xmlns="http://www.w3.org/2000/svg"><style>.keep{fill:red}</style><path class="keep" d="M0 0h10v10z"/></svg>');
  assert.match(result.data, /style="fill:red"/);
  assert.doesNotMatch(result.data, /<style/);
});

test('patched domutils keeps the build-time selector consumers working', () => {
  const { createRequire } = require('node:module');
  const svg = '<svg xmlns="http://www.w3.org/2000/svg"><style>.keep{fill:red}</style><path class="keep" d="M0 0h10v10z"/></svg>';
  const cssnanoSvgo = createRequire(require.resolve('postcss-svgo'))('svgo');
  assert.match(cssnanoSvgo.optimize(svg).data, /style="fill:red"/);
  // html-webpack-plugin reports build errors through pretty-error and renderkid,
  // which match their style rules with css-select's default adapter. domutils 4
  // no longer re-exports domhandler's type guards, so renderkid carries css-select 7.
  const PrettyError = createRequire(require.resolve('html-webpack-plugin'))('pretty-error');
  const rendered = new PrettyError().withoutColors().render(new Error('synthetic build failure'));
  assert.match(rendered, /^ {2}Error: synthetic build failure$/m);
  assert.match(rendered, /^ {2}- \S/m);
  const { parseDocument, parseFeed, DomUtils } = require('htmlparser2');
  const document = parseDocument('<main><p class="keep">selected</p><p>other</p></main>');
  assert.equal(DomUtils.textContent(document), 'selectedother');
  assert.equal(DomUtils.getOuterHTML(document), '<main><p class="keep">selected</p><p>other</p></main>');
  assert.equal(parseFeed('<rss><channel><title>feed</title><item><title>entry</title></item></channel></rss>').items[0].title, 'entry');
});

test('patched parse5 keeps the MathJax server DOM parsing and rendering', async () => {
  const { createRequire } = require('node:module');
  const { JSDOM } = createRequire(require.resolve('rehype-mathjax'))('jsdom');
  const dom = new JSDOM('<!doctype html><table><tr><td>a<p>b</table><svg><path d="M0 0"/></svg>');
  assert.equal(dom.window.document.body.innerHTML, '<table><tbody><tr><td>a<p>b</p></td></tr></tbody></table><svg><path d="M0 0"></path></svg>');
  assert.equal(JSDOM.fragment('<li>1<li>2').childNodes.length, 2);
  const { unified } = await import('unified');
  const { default: rehypeMathjax } = await import('rehype-mathjax');
  const tree = { type: 'root', children: [{ type: 'element', tagName: 'code', properties: { className: ['language-math', 'math-inline'] }, children: [{ type: 'text', value: 'x^2' }] }] };
  const rendered = await unified().use(rehypeMathjax).run(tree);
  assert.equal(rendered.children[0].tagName, 'mjx-container');
  assert.equal(rendered.children[0].children[0].tagName, 'svg');
});
