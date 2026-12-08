"""Roots Text Analysis - AWS document/text analysis as MCP tools.

Wraps Amazon Textract's document-analysis API as three tools: AnalyzeDocument
(synchronous; splits multi-page documents and is the default route for any
document up to ``max_source_document_bytes``, 25 MiB by default) and the
StartDocumentAnalysis / GetDocumentAnalysis pair (asynchronous; for documents
over that cap, or hundreds of documents in one task).
"""
