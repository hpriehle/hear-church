#!/usr/bin/env bash
# What the Mac app's Remove box and download bar say, without a Mac: runs their own source lines in Swift on Linux.
#   tests/swift_texts.sh [engine's /api/packages address]     (needs Docker; it is not the app: no window, no SwiftUI)
set -euo pipefail
S="$(cd "$(dirname "$0")/../mac/HearChurch/Sources" && pwd)"
LIVE="${1:+$(curl -fsS "$1")}"
{
  echo 'import Foundation'
  sed -n '/^struct PackageStatus/,/^}/p; /^struct PackageList/p' "$S/Engine.swift"
  echo 'enum LanguageSelector {'; sed -n '/static func list(/,/^    }/p' "$S/LanguageSelector.swift"; echo '}'
  echo 'enum Format {'; sed -n '/static func size(/,/^    }/p' "$S/OnboardingView.swift"; echo '}'
  cat <<'SWIFT'
func Text(_ s: String) -> String { s }
struct Language { let id: String; let sizeMB: Double }
struct Model { let packages: [PackageStatus]; func package(_ id: String) -> PackageStatus? { packages.first { $0.id == id } } }
func removeBox(_ model: Model, _ language: Language) -> String {
SWIFT
  grep 'Text("This deletes its voices and frees' "$S/SettingsView.swift"
  echo '}'; echo 'func bar(_ active: [PackageStatus]) -> String {'
  grep 'Text("Downloading \\(' "$S/MainView.swift"
  cat <<'SWIFT'
}
func decode(_ json: String) -> Model { Model(packages: try! JSONDecoder().decode(PackageList.self, from: Data(json.utf8)).packages) }
func pkg(_ id: String, _ name: String, _ size: Int, _ rest: String = "") -> String {
    "{\"id\":\"\(id)\",\"name\":\"\(name)\",\"state\":\"ready\",\"error\":\"\",\"size_mb\":\(size),\"done_mb\":0\(rest)}"
}
func check(_ what: String, _ got: String, _ want: String) {
    print(got.contains(want) ? "PASS" : "FAIL", "|", what, "|", got)
    if !got.contains(want) { failed = true }
}
var failed = false
let wo = Language(id: "wo", sizeMB: 634)
for (what, rest, want) in [("Wolof, Chinese installed too", ",\"frees_mb\":629.0", "frees 629 MB."), ("Wolof, the last one", ",\"frees_mb\":1390.9", "frees 1.4 GB."),
                           ("engine sends null", ",\"frees_mb\":null", "frees 835 MB."), ("older engine, no field", "", "frees 835 MB.")] {
    check(what, removeBox(decode("{\"packages\":[\(pkg("wo", "Wolof voice", 835, rest))]}"), wo), want)
}
check("package not listed", removeBox(Model(packages: []), wo), "frees 634 MB.")
let three = decode("{\"packages\":[\(pkg("speech", "Speech recognition", 1615)),\(pkg("zh", "Chinese voice", 377)),\(pkg("wo", "Wolof voice", 835))]}").packages
check("three downloads", bar(three) + "|", "Downloading speech recognition, Chinese voice and Wolof voice|")
check("two downloads", bar(Array(three.prefix(2))) + "|", "Downloading speech recognition and Chinese voice|")
check("one download", bar(Array(three.suffix(1))) + "|", "Downloading Wolof voice|")
if let live = ProcessInfo.processInfo.environment["LIVE"], !live.isEmpty {
    let model = decode(live)
    for p in model.packages where p.id != "speech" { print("LIVE | \(p.name), \(p.state) |", removeBox(model, Language(id: p.id, sizeMB: 0))) }
    let active = model.packages.filter { $0.state == "downloading" }
    if !active.isEmpty { print("LIVE | download bar |", bar(active)) }
}
exit(failed ? 1 : 0)
SWIFT
} | docker run --rm -i -e LIVE="$LIVE" swift:6.2 sh -c 'cat > /tmp/main.swift && swiftc -o /tmp/texts /tmp/main.swift && /tmp/texts'
