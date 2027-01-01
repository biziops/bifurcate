"""Build the pages in docs/ from site/ and docs/protocol/*.md. Standard library only.

    python3 site/build.py           write the pages
    python3 site/build.py --check   fail if docs/ is out of date

Text in site/pages holds both languages side by side: [[English || 中文]].
"""
from pathlib import Path
import hashlib, html, json, re, sys

SITE = Path(__file__).resolve().parent
DOCS = SITE.parent / 'docs'
ORIGIN = 'https://bifurc.org'
REPO = 'https://github.com/biziops/bifurcate'
LANGS = ('en', 'zh')
# name: path, crumb, title, description, source that the page shows
PAGES = {
    'home': ('/', ('Overview', '概览'), ('Bifurcate | From resource usage to a bill', 'Bifurcate | 从资源用量到账单'),
             ('Bifurcate measures what each customer used and bills it at the prices you set. Your own payment provider collects the money; it never passes through Bifurcate.',
              'Bifurcate 测量每个客户用了多少，按你定的单价算出账单。钱由你自己的收款方收取，不经过 Bifurcate。')),
    'install': ('/install/', ('Install', '安装'), ('Install | Bifurcate', '安装 | Bifurcate'),
                ('Verify and install the Bifurcate collector from a signed wheel, Homebrew, APT or Helm.',
                 '用已验签的 wheel、Homebrew、APT 或 Helm 安装 Bifurcate 采集器。')),
    'protocol': ('/protocol/', ('Protocol', '接入协议'), ('Provider protocol | Bifurcate', '身份服务接入协议 | Bifurcate'),
                 ('What an identity provider must support to sign people in at bifurc.org, list their applications and report usage.',
                  '身份服务要用于登录 bifurc.org、列出应用和提供用量，需需要满足哪些要求。')),
    'api': ('/docs/api/', ('API', '接口文档'), ('API reference | Bifurcate', '接口文档 | Bifurcate'),
            ('What the collector and the billing service offer, and what an identity provider may add.',
             '采集器和计费服务提供哪些接口，身份服务还可以提供什么。')),
}
# The schema is English only. A field missing here stops the build.
FIELDS = {
    'eventId': ('Same ID, same content. Counted once.', '同一 ID 内容必须相同，只计一次。'),
    'resourceRef': ('What was used. Equals the application id in an application list.', '用量属于哪个资源，等于应用列表里的应用 id。'),
    'meter': ('What is measured.', '计量项。'),
    'quantity': ('The measured amount, zero or more.', '测得的数量，不小于 0。'),
    'unit': ('Unit of the quantity.', '数量的单位。'),
    'periodStart': ('Start of the measured period.', '计量时段的开始时间。'),
    'periodEnd': ('End of the measured period.', '计量时段的结束时间。'),
    'schemaVersion': ('Collector 0.6.0 sends usage.re8ch.com/v1.', '采集器 0.6.0 发送 usage.re8ch.com/v1。'),
    'tenantRef': ('Who used it, as the provider names its tenants.', '使用者，按提供方自己的租户命名。'),
    'serviceClass': ('Kind of service, such as compute.workload.v1.', '服务类别，例如 compute.workload.v1。'),
    'regionRef': ('Region or source of the measurement.', '测量所在的区域或来源。'),
    'observedAt': ('When the quantity was observed.', '观测到该数量的时间。'),
    'sourceOperationId': ('The operation at the source that produced the event.', '来源系统里产生该事件的操作。'),
    'dimensions': ('Further details, such as the resource type.', '更多细节，例如资源类型。'),
    'pricingApplied': ('Whether a price was applied.', '是否已经计价。'),
    'accountingPosted': ('Whether the event was posted to accounts.', '是否已经记账。'),
    'cost': ('Only when pricingApplied is true. An amount to bill, not a payment.', '仅当 pricingApplied 为 true。这是应计金额，不是收款。'),
    'currency': ('Currency of the cost.', '金额的币种。'),
}
# From usage to payment, with one set of numbers all the way. tests/test_site.py checks them against the collector.
# owner, step, what happens, the number, how it comes about; then the label of the arrow to the next step
STEPS = (
    (('Your platform', '你的平台'), ('1 Usage', '1 用量'), (('A customer reserves', 'CPU for an app.'), ('客户的应用', '预留了 CPU。')),
     ('2 cores', '2 核'), ('held for 1 hour', '占用 1 小时'), (('metrics',), ('读取指标',))),
    (('Bifurcate', 'Bifurcate'), ('2 Metering', '2 计量'), (('One record a minute,', 'kept until delivered.'), ('每分钟记一条，', '送达之前不会丢。')),
     ('7,200 core-s', '7,200 核秒'), ('2 × 60 s × 60 records', '2 核 × 60 秒 × 60 条'), (('usage', 'events'), ('用量事件',))),
    (('Bifurcate, or your own', 'Bifurcate，或你自己的'), ('3 Bill', '3 账单'), (('Your price turns records', 'into one bill line.'), ('按你定的单价，', '算成账单上的一行。')),
     ('$0.40', '¥0.40'), ('2 core-hours × $0.20', '2 核时 × ¥0.20'), (('amount', 'due'), ('应付金额',))),
    (('Your payment provider', '你的收款方'), ('4 Payment', '4 收款'), (('The customer pays you,', 'the way you choose.'), ('客户直接付给你，', '用哪家由你决定。')),
     ('$0.40', '¥0.40'), ('never passes Bifurcate', '不经过 Bifurcate'), None),
)
SECTIONS = ('sign-in', 'applications', 'usage-events', 'own-copy')  # one per "## " heading


def href(name, lang):
    return ('/zh' if lang == 'zh' else '') + PAGES[name][0]


def pick(text, lang):
    return re.sub(r'\[\[(.*?) \|\| (.*?)\]\]', lambda m: m[1 + LANGS.index(lang)], text, flags=re.S)


def inline(text, lang):
    def link(m):
        url = m[2]
        if url in ('v0.md', 'v0.zh.md'):
            url = href('protocol', 'zh' if 'zh' in url else 'en')
        elif not url.startswith('https://'):
            url = '/protocol/' + url
            assert (DOCS / url[1:]).exists(), url
        return f'<a href="{url}">{m[1]}</a>'
    parts = re.split(r'(`[^`]+`)', text)
    for i, part in enumerate(parts):
        if i % 2:
            parts[i] = f'<code>{html.escape(part[1:-1])}</code>'
        else:
            part = re.sub(r'<(https://[^>\s]+)>', r'[\1](\1)', part)
            parts[i] = html.escape(part, quote=False)
    # Code inside a link text is already rendered here, so links come last.
    return re.sub(r'\[((?:[^\[\]])+)\]\(([^)\s]+)\)', link, ''.join(parts))


def markdown(text, lang):
    """The subset docs/protocol uses: headings, paragraphs, lists, tables and fenced code."""
    out, sections = [], iter(SECTIONS)
    blocks = re.findall(r'```\w*\n.*?\n```|(?:(?!```)[^\n]+\n?)+', text, flags=re.S)
    for block in blocks:
        lines = block.strip('\n').split('\n')
        first = lines[0]
        if first.startswith('```'):
            out.append(f'<pre><code>{html.escape(chr(10).join(lines[1:-1]), quote=False)}</code></pre>')
        elif first.startswith('# '):
            continue  # The page head has the title.
        elif first.startswith('## '):
            out.append(f'<h2 id="{next(sections)}">{inline(first[3:], lang)}</h2>')
        elif first.startswith('### '):
            out.append(f'<h3>{inline(first[4:], lang)}</h3>')
        elif first.startswith('|'):
            rows = [[inline(c.strip(), lang) for c in re.split(r'(?<!\\)\|', line.strip('|'))] for line in lines if not re.match(r'\|[-|: ]+$', line)]
            head, *body = rows
            out.append('<div class="card table-card"><table><thead><tr>' + ''.join(f'<th>{c}</th>' for c in head) + '</tr></thead><tbody>' +
                       ''.join('<tr>' + ''.join(f'<td>{c}</td>' for c in row) + '</tr>' for row in body) + '</tbody></table></div>')
        elif re.match(r'(- |\d+\. )', first):
            tag = 'ul' if first.startswith('- ') else 'ol'
            items = re.split(r'^(?:- |\d+\. )', block.strip('\n'), flags=re.M)[1:]
            out.append(f'<{tag}>' + ''.join(f'<li>{inline(i.strip(), lang)}</li>' for i in items) + f'</{tag}>')
        else:
            out.append(f'<p>{inline(" ".join(lines), lang)}</p>')
    assert next(sections, None) is None, 'SECTIONS does not match the headings'
    return out


def fields(lang):
    schema = json.loads((DOCS / 'protocol/usage-event.schema.json').read_text())
    assert set(FIELDS) == set(schema['properties']), 'FIELDS does not match the schema'
    n, rows = LANGS.index(lang), ''
    for name, texts in FIELDS.items():
        spec, need = schema['properties'][name], name in schema['required']
        kind = spec.get('format') or spec['type']
        pill = '<span class="pill">[[Required || 必需]]</span>' if need else '<span class="pill muted">[[Optional || 可选]]</span>'
        rows += f'<tr><td><code>{name}</code></td><td><span class="chip">{kind}</span></td><td>{pill}</td><td>{html.escape(texts[n])}</td></tr>'
    return ('<div class="card table-card"><table class="directory fields"><thead><tr><th>[[Field || 字段]]</th><th>[[Type || 类型]]</th>'
            f'<th>[[Presence || 是否必需]]</th><th>[[Meaning || 含义]]</th></tr></thead><tbody>{rows}</tbody></table></div>')


def spec(lang):
    parts = markdown((DOCS / 'protocol' / ('v0.zh.md' if lang == 'zh' else 'v0.md')).read_text(), lang)
    parts.insert(parts.index(next(p for p in parts if p.startswith('<h2 id="own-copy"'))), fields(lang))
    return '\n'.join(p for p in parts if not re.fullmatch(r'<p><a href="(/zh)?/protocol/">[^<]*</a></p>', p))


def flow(lang, upright):
    """STEPS as a drawing: side by side, or one below the other for narrow screens."""
    n, out = LANGS.index(lang), []
    w, h, gap = (300, 210, 54) if upright else (212, 212, 87)
    width, height = (w + 4, 4 * h + 3 * gap + 4) if upright else (4 * w + 3 * gap + 4, h + 4)
    text = lambda x, y, kind, value, anchor='': f'<text x="{x}" y="{y}" class="{kind}"{anchor}>{html.escape(value)}</text>'
    for i, (owner, step, what, number, how, arrow) in enumerate(STEPS):
        x, y = (2, 2 + i * (h + gap)) if upright else (2 + i * (w + gap), 2)
        out.append(f'<g{" class=own" if i in (1, 2) else ""}><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14"/>'.replace('class=own', 'class="own"'))
        left = x + 18
        out.append(text(left, y + 28, 'owner', owner[n]) + text(left, y + 57, 'step', step[n]))
        out.extend(text(left, y + 84 + 20 * k, 'what', row) for k, row in enumerate(what[n]))
        line = y + 122
        out.append(f'<path class="rule" d="M{left} {line}H{x + w - 18}"/>' + text(left, line + 40, 'number', number[n]) + text(left, line + 66, 'how', how[n]) + '</g>')
        if arrow and upright:
            a, b, c = x + 30, y + h + 6, y + h + gap - 6
            out.append(f'<path class="arrow" d="M{a} {b}V{c}M{a - 6} {c - 7}L{a} {c}L{a + 6} {c - 7}"/>' + text(a + 18, (b + c) // 2 + 5, 'label', ' '.join(arrow[n])))
        elif arrow:
            a, b, c = x + w + 8, x + w + gap - 8, y + h // 2
            out.append(f'<path class="arrow" d="M{a} {c}H{b}M{b - 7} {c - 6}L{b} {c}L{b - 7} {c + 6}"/>')
            rows = arrow[n]
            out.extend(text((a + b) // 2, c - 12 - 17 * (len(rows) - 1 - k), 'label', row, ' text-anchor="middle"') for k, row in enumerate(rows))
    kind = 'upright' if upright else 'across'
    return (f'<svg class="steps {kind}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="steps-{kind}"><title id="steps-{kind}">'
            '[[From usage to payment: your platform is used, Bifurcate meters and bills, your payment provider collects. || '
            '从用量到收款：你的平台产生用量，Bifurcate 计量和出账，你的收款方收款。]]</title>' + ''.join(out) + '</svg>')


def openapi(lang):
    event = json.loads((SITE / 'example-event.json').read_text())
    schema = json.loads((DOCS / 'protocol/usage-event.schema.json').read_text())
    schema = {k: v for k, v in schema.items() if not k.startswith('$')}
    for name, texts in FIELDS.items():
        schema['properties'][name]['description'] = texts[LANGS.index(lang)]
    schema['description'] = pick('[[A measured quantity over a period. || 一段时间内测得的数量。]]', lang)
    # The bill that the included service makes of the example on the home page.
    line = {'resourceRef': event['resourceRef'], 'meter': event['meter'], 'periodStart': '2027-01-01T00:00:00Z', 'periodEnd': '2027-01-01T01:00:00Z', 'events': 60,
            'measured': {'quantity': '7200', 'unit': 'core-second', 'per': '3600'}, 'quantity': '2', 'unit': 'core-hour', 'unitPrice': '0.2', 'amount': '0.40'}
    bill = {'id': '1', 'issuedAt': '2027-01-01T02:00:00Z', 'tenantRef': event['tenantRef'], 'before': '2027-01-01T01:00:00Z', 'currency': 'CNY', 'lines': [line], 'total': '0.40'}
    values = {'{{bill}}': bill, '{{draft}}': {k: v for k, v in bill.items() if k not in ('id', 'issuedAt')} | {'unpriced': []},
              '{{summary}}': {k: v for k, v in bill.items() if k != 'lines'}, '{{event}}': event, '{{eventId}}': event['eventId'], '{{schema}}': schema, '{{version}}': (SITE / 'version.txt').read_text().strip()}

    def fill(node):
        if isinstance(node, dict):
            return {k: fill(v) for k, v in node.items()}
        if isinstance(node, list):
            return [fill(v) for v in node]
        return values.get(node, pick(node, lang)) if isinstance(node, str) else node
    return fill(json.loads((SITE / 'openapi.json').read_text()))


def operations(lang):
    """The list shown before the reference, which needs a large script."""
    doc, rows = openapi(lang), ''
    for tag in doc['tags']:
        for path, item in doc['paths'].items():
            for method, op in item.items():
                if method == 'servers' or tag['name'] not in op['tags']:
                    continue
                stable = op['x-scalar-stability'] == 'stable'
                where = path
                if tag['name'] in ('provider', 'quota'):  # You choose the path.
                    where = re.search(r'[\w.]+$', item['servers'][0]['description'])[0]
                rows += (f'<tr><td><span class="method{" get" if method == "get" else ""}">{method.upper()}</span> <code>{where}</code></td><td>{op["summary"]}</td>'
                         f'<td>{tag["x-displayName"]}</td><td><span class="pill{"" if stable else " warn"}">' + ('[[Stable || 稳定]]' if stable else '[[May change || 可能变化]]') + '</span></td></tr>')
    return ('<div class="card table-card"><table class="directory api"><thead><tr><th>[[Request || 请求]]</th><th>[[Purpose || 用途]]</th>'
            f'<th>[[Provided by || 由谁提供]]</th><th>[[Status || 状态]]</th></tr></thead><tbody>{rows}</tbody></table></div>')


def example():
    event = json.loads((SITE / 'example-event.json').read_text())
    return html.escape(json.dumps({k: event[k] for k in ('eventId', 'tenantRef', 'resourceRef', 'meter', 'quantity', 'unit', 'periodStart', 'periodEnd', 'pricingApplied')}, indent=2), quote=False)


def page(name, lang):
    path, crumb, title, description = PAGES[name]
    n = LANGS.index(lang)
    attr = lambda value: html.escape(json.dumps(value, ensure_ascii=False))
    languages = [{'label': 'English', 'value': 'en', 'href': href(name, 'en')}, {'label': '简体中文', 'value': 'zh-CN', 'href': href(name, 'zh')}]
    links = [{'label': PAGES[p][1][n], 'href': href(p, lang), **({'current': True} if p == name else {})} for p in PAGES]
    links.append({'label': 'GitHub', 'href': REPO})
    about = {'@context': 'https://schema.org', '@type': ['SoftwareApplication', 'SoftwareSourceCode'], 'name': 'Bifurcate Collector',
             'url': ORIGIN + href('home', lang), 'description': PAGES['home'][3][n], 'applicationCategory': 'DeveloperApplication',
             'operatingSystem': 'Python 3.11+', 'downloadUrl': REPO + '/releases', 'codeRepository': REPO}
    values = {
        'lang': ('en', 'zh-CN')[n], 'short': lang, 'title': title[n], 'description': description[n], 'crumb': crumb[n],
        'url': ORIGIN + href(name, lang), 'url_en': ORIGIN + path, 'url_zh': ORIGIN + '/zh' + path, 'path': href(name, lang),
        'home': href('home', lang), 'install': href('install', lang), 'protocol': href('protocol', lang), 'repo': REPO,
        'api': href('api', lang), 'flow': flow(lang, False) + flow(lang, True) if name == 'home' else '', 'example': example(), 'prices': html.escape((SITE.parent / 'examples/prices.json').read_text().strip(), quote=False),
        'operations': operations(lang) if name == 'api' else '',
        'languages': attr(languages), 'links': attr(links),
        'about': f'<script type="application/ld+json">{json.dumps(about, ensure_ascii=False)}</script>\n' if name == 'home' else '',
        'spec': spec(lang) if name == 'protocol' else '', 'version': (SITE / 'version.txt').read_text().strip(),
    }
    values['body'] = (SITE / 'pages' / f'{name}.html').read_text().strip()
    text = (SITE / 'shell.html').read_text()
    for _ in range(2):  # The body has placeholders too.
        text = re.sub(r'\{\{(\w+)\}\}', lambda m: values[m[1]], text)
    return pick(text, lang)


def build():
    out = {}
    for name in PAGES:
        for lang in LANGS:
            out[href(name, lang).lstrip('/') + 'index.html'] = page(name, lang)
    for lang in LANGS:
        out[href('api', lang).lstrip('/') + 'openapi.json'] = json.dumps(openapi(lang), ensure_ascii=False, indent=2) + '\n'
    urls = ''.join(f'<url><loc>{ORIGIN}{href(name, lang)}</loc></url>' for name in PAGES for lang in LANGS)
    out['sitemap.xml'] = f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n'
    out['app/app.js'] = (DOCS / 'app/app.js').read_text()
    out['app/index.html'] = (DOCS / 'app/index.html').read_text()
    # Browsers keep scripts and styles for hours, so each address carries a hash of its content.
    # texts.js comes first: its address is part of app.js.
    for asset in ('app/texts.js', 'app/app.js', 'app/app.css', 'boot.js', 'site.js', 'site.css',
                  'docs/api/reference.js', 'docs/api/openapi.json', 'zh/docs/api/openapi.json'):
        content = out.get(asset) or (DOCS / asset).read_text()
        version = hashlib.sha256(content.encode()).hexdigest()[:10]
        leaf = re.escape(asset.split('/')[-1])
        address = rf'(?<=")/{re.escape(asset)}(\?v=\w+)?(?=")|(?<=\')\./{leaf}(\?v=\w+)?(?=\')'
        users = 0
        for file, text in out.items():
            out[file], hits = re.subn(address, lambda m: m[0].split('?')[0] + '?v=' + version, text)
            users += hits
        assert users, asset + ' is not used'
    return out


if __name__ == '__main__':
    stale = [f for f, text in build().items() if not (DOCS / f).exists() or (DOCS / f).read_text() != text]
    if '--check' in sys.argv:
        if stale:
            sys.exit('Out of date, run python3 site/build.py: ' + ', '.join(stale))
    else:
        for file, text in build().items():
            (DOCS / file).parent.mkdir(parents=True, exist_ok=True)
            (DOCS / file).write_text(text)
        print('Updated: ' + (', '.join(stale) or 'nothing'))
