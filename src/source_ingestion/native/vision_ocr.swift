import Foundation
import Vision

// Invoked by source_ingestion.ocr; all paths are validated by the Python wrapper.
guard CommandLine.arguments.count == 3 else {
    fputs("Usage: vision_ocr.swift request.json response.json\n", stderr)
    exit(2)
}
let requestURL = URL(fileURLWithPath: CommandLine.arguments[1])
let outputURL = URL(fileURLWithPath: CommandLine.arguments[2])
let payload = try JSONSerialization.jsonObject(with: Data(contentsOf: requestURL)) as! [String: Any]
let images = payload["images"] as! [[String: Any]]
let languages = payload["languages"] as? [String] ?? []
var results: [String: [String: Any]] = [:]
for item in images {
    let path = item["path"] as! String
    let url = URL(fileURLWithPath: item["absolute_path"] as! String)
    if !FileManager.default.fileExists(atPath: url.path) {
        results[path] = ["status": "missing", "text": "", "error": "Image is missing"]
        continue
    }
    do {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = true
        if !languages.isEmpty { request.recognitionLanguages = languages }
        let handler = VNImageRequestHandler(url: url, options: [:])
        try handler.perform([request])
        let lines = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }
        let text = lines.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        results[path] = ["status": text.isEmpty ? "no_text" : "recognized", "text": text, "lines": lines.count]
    } catch {
        results[path] = ["status": "failed", "text": "", "error": String(describing: error)]
    }
}
let encoded = try JSONSerialization.data(withJSONObject: results, options: [.prettyPrinted, .sortedKeys])
try encoded.write(to: outputURL, options: .atomic)
