"""Explicit live smoke with real providers and an isolated anonymous session."""
import argparse
from io import BytesIO
import time
import httpx
from docx import Document


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--poll-timeout", type=int, default=360)
    args = parser.parse_args()
    with httpx.Client(base_url=args.url.rstrip("/") + "/api/docagent/v1", timeout=30) as client:
        def request(method, path, body=None):
            response = client.request(method, path, json=body)
            response.raise_for_status()
            return response.json()

        def poll(run):
            for _ in range(args.poll_timeout):
                value = request("GET", "/runs/" + run["run_id"])
                if value["status"] == "completed":
                    return value
                if value["status"] in {"failed", "cancelled"}:
                    raise RuntimeError(value["error"])
                time.sleep(1)
            raise TimeoutError("Run polling deadline")

        def indexed(doc_id):
            for _ in range(args.poll_timeout):
                value = request("GET", "/documents/" + doc_id)
                if value["indexing_state"] == "ready":
                    return value
                if value["indexing_state"] == "failed":
                    raise RuntimeError("Indexing failed; check worker logs, local E5 model and FAISS storage")
                time.sleep(1)
            raise TimeoutError("Index polling deadline")

        token = request("POST", "/sessions")["token"]
        client.headers["Authorization"] = "Bearer " + token
        doc = request("POST", "/documents", {"title": "Apollo 11 visitor note", "text":
            "# Apollo 11\n\nApollo 11 landed humans on the Moon in July 1969. It was a important achievement.\n\nThe mission have inspired many students."})
        doc_id = doc["id"]
        doc = indexed(doc_id)
        analyzed = poll(request("POST", f"/documents/{doc_id}/analyses", {"revision_id": doc["current_revision_id"]}))
        findings = request("GET", f"/documents/{doc_id}/findings")
        sources = {c["source_id"] for f in findings["findings"] for c in f["detail"].get("citations", [])}
        assert sources, "No published citations: external research/verification not demonstrated"
        for source_id in sources:
            assert request("GET", "/sources/" + source_id)["evidence"]
        blocks = [b["id"] for b in doc["revision"]["blocks"] if b["kind"] == "paragraph"]
        rewritten = poll(request("POST", f"/documents/{doc_id}/proposals", {"revision_id": doc["current_revision_id"],
            "selected_block_ids": blocks, "instruction": "Correct grammar in each paragraph, preserving factual meaning and uncertainty."}))
        proposals = request("GET", f"/documents/{doc_id}/proposals")
        generated_ids = rewritten["result"]["proposal_ids"] + analyzed["result"]["proposal_ids"]
        proposals = [p for p in proposals if p["id"] in generated_ids and p["status"] == "pending"]
        if len(proposals) < 2:
            raise RuntimeError("Need two proposals to exercise both accept and reject")
        request("POST", f"/proposals/{proposals[1]['id']}/decisions", {"decision": "reject", "expected_current_revision": doc["current_revision_id"]})
        request("POST", f"/proposals/{proposals[0]['id']}/decisions", {"decision": "accept", "expected_current_revision": doc["current_revision_id"]})
        doc = indexed(doc_id)
        answer = poll(request("POST", f"/documents/{doc_id}/messages", {
            "revision_id": doc["current_revision_id"], "message": "According to this document, when did Apollo 11 land on the Moon?"}))
        assert answer["result"]["answer"]["passages"], "Assistant returned no cited passages"
        summarized = poll(request("POST", f"/documents/{doc_id}/summaries", {"revision_id": doc["current_revision_id"]}))
        output_id = summarized["result"]["output_id"]
        output = request("GET", "/outputs/" + output_id)
        assert output["status"] == "draft"
        request("POST", f"/outputs/{output_id}/decisions", {"decision": "approve", "expected_current_revision": doc["current_revision_id"]})
        export = request("POST", f"/documents/{doc_id}/exports", {"format": "docx", "output_id": output_id})
        response = client.get("/exports/" + export["id"] + "/download")
        response.raise_for_status()
        reloaded = Document(BytesIO(response.content))
        text = "\n".join(p.text for p in reloaded.paragraphs)
        assert output["content"] in text and "Unresolved issues" in text
        print({"document_id": doc_id, "coverage": analyzed["coverage"], "sources": len(sources),
               "accepted": 1, "rejected": 1, "assistant": "cited", "output_id": output_id, "docx_reload": "passed"})


if __name__ == "__main__":
    main()
