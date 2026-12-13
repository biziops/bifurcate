class BifurcateCollector < Formula
  desc "Prometheus usage collector with a persistent SQLite outbox"
  homepage "https://bifurc.org/"
  url "https://github.com/biziops/bifurcate/releases/download/v0.4.3/bifurcate_collector-0.4.3-py3-none-any.whl", using: :nounzip
  version "0.4.3"
  sha256 "f0d0edb68b9d364b24b57224a8dac94a373c423f1ab99b62fe64d9b3cef9f95f"

  depends_on "python@3.13"

  def install
    python = Formula["python@3.13"].opt_bin/"python3.13"
    system python, "-m", "zipfile", "-e", "bifurcate_collector-0.4.3-py3-none-any.whl", libexec
    (bin/"bifurcate-collector").write <<~EOS
      #!/bin/sh
      exec "#{python}" -I "#{libexec}/bifurcate_collector.py" "$@"
    EOS
  end

  test do
    assert_match "--outbox", shell_output("#{bin}/bifurcate-collector --help")
  end
end
