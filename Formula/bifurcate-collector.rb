class BifurcateCollector < Formula
  desc "Prometheus usage collector with a persistent SQLite outbox"
  homepage "https://bifurc.org/"
  url "https://github.com/biziops/bifurcate/releases/download/v0.4.2/bifurcate_collector-0.4.2-py3-none-any.whl", using: :nounzip
  version "0.4.2"
  sha256 "c772c31d4cde63f00cb48dfc93939b9ef2b35c5e172b619d7af3f1cc9c69b250"

  depends_on "python@3.13"

  def install
    python = Formula["python@3.13"].opt_bin/"python3.13"
    system python, "-m", "zipfile", "-e", "bifurcate_collector-0.4.2-py3-none-any.whl", libexec
    (bin/"bifurcate-collector").write <<~EOS
      #!/bin/sh
      exec "#{python}" -I "#{libexec}/bifurcate_collector.py" "$@"
    EOS
  end

  test do
    assert_match "--outbox", shell_output("#{bin}/bifurcate-collector --help")
  end
end
