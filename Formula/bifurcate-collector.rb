class BifurcateCollector < Formula
  desc "Prometheus usage collector with a persistent SQLite outbox"
  homepage "https://bifurc.org/"
  url "https://github.com/biziops/bifurcate/releases/download/v0.4.4/bifurcate_collector-0.4.4-py3-none-any.whl", using: :nounzip
  version "0.4.4"
  sha256 "76b01c885d2548f65194ccf9ebe903d00fa55fce668f30314a3721fd027a3f52"

  depends_on "python@3.13"

  def install
    python = Formula["python@3.13"].opt_bin/"python3.13"
    system python, "-m", "zipfile", "-e", "bifurcate_collector-0.4.4-py3-none-any.whl", libexec
    (bin/"bifurcate-collector").write <<~EOS
      #!/bin/sh
      exec "#{python}" -I "#{libexec}/bifurcate_collector.py" "$@"
    EOS
  end

  test do
    assert_match "--outbox", shell_output("#{bin}/bifurcate-collector --help")
  end
end
