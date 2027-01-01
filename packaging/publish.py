"""Materialize release metadata. Never rebuild a wheel in a downstream channel."""
from pathlib import Path
import base64, hashlib, json, os, re, subprocess, sys

tag = os.environ['GITHUB_REF_NAME']
assert re.fullmatch(r'v\d+\.\d+\.\d+',tag)
v = tag[1:]
wheel = Path('dist') / f'bifurcate_collector-{v}-py3-none-any.whl'
sha = hashlib.sha256(wheel.read_bytes()).hexdigest()
formula = Path('Formula/bifurcate-collector.rb')
formula.parent.mkdir(exist_ok=True)
formula.write_text(f'''class BifurcateCollector < Formula
  desc "Prometheus usage collector with a persistent SQLite outbox"
  homepage "https://bifurc.org/"
  url "https://github.com/biziops/bifurcate/releases/download/{tag}/{wheel.name}", using: :nounzip
  version "{v}"
  sha256 "{sha}"

  depends_on "python@3.13"

  def install
    python = Formula["python@3.13"].opt_bin/"python3.13"
    system python, "-m", "zipfile", "-e", "{wheel.name}", libexec
    (bin/"bifurcate-collector").write <<~EOS
      #!/bin/sh
      exec "#{{python}}" -I "#{{libexec}}/bifurcate_collector.py" "$@"
    EOS
    (bin/"bifurcate-billing").write <<~EOS
      #!/bin/sh
      exec "#{{python}}" -I "#{{libexec}}/bifurcate_billing.py" "$@"
    EOS
  end

  test do
    assert_match "--outbox", shell_output("#{{bin}}/bifurcate-collector --help")
    assert_match "--prices", shell_output("#{{bin}}/bifurcate-billing --help")
  end
end
''')
Path('site/version.txt').write_text(v+'\n')
subprocess.run([sys.executable,'site/build.py'],check=True)
for page in [Path('README.md')]:
    page.write_text(re.sub(r'(?<=v)\d+\.\d+\.\d+|(?<=collector-)\d+\.\d+\.\d+|(?<=--version )\d+\.\d+\.\d+',v,page.read_text()))
paths=['docs','Formula','site/version.txt','README.md']
subprocess.run(['git','add','--',*paths],check=True)
changed=subprocess.check_output(['git','diff','--cached','--name-only'],text=True).splitlines()
if changed:
    changes=[dict(path=p,contents=base64.b64encode(Path(p).read_bytes()).decode()) for p in changed]
    query='mutation($input:CreateCommitOnBranchInput!){createCommitOnBranch(input:$input){commit{oid}}}'
    data=dict(branch=dict(repositoryNameWithOwner='biziops/bifurcate',branchName='main'),
              expectedHeadOid=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
              message=dict(headline=f'Publish verified distribution indexes for {tag}'),
              fileChanges=dict(additions=changes))
    subprocess.run(['gh','api','graphql','--input','-'],input=json.dumps(dict(query=query,variables=dict(input=data))),text=True,check=True)
