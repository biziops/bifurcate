class BifurcateCollector < Formula
  desc "Prometheus usage collector with a persistent SQLite outbox"
  homepage "https://bifurc.org/"
  url "https://github.com/biziops/bifurcate/releases/download/v0.6.0/bifurcate_collector-0.6.0-py3-none-any.whl", using: :nounzip
  version "0.6.0"
  sha256 "81ff5531a4417a7ab8d319a6df95d6d88c8649b753af04de4f120f9f1164797a"

  depends_on "python@3.13"

  def install
    python = Formula["python@3.13"].opt_bin/"python3.13"
    system python, "-m", "zipfile", "-e", "bifurcate_collector-0.6.0-py3-none-any.whl", libexec
    (bin/"bifurcate-collector").write <<~EOS
      #!/bin/sh
      exec "#{python}" -I "#{libexec}/bifurcate_collector.py" "$@"
    EOS
  end

  test do
    assert_match "--outbox", shell_output("#{bin}/bifurcate-collector --help")
  end
end
