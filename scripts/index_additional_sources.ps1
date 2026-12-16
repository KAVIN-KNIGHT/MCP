$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$datasets = Join-Path $root 'datasets'
$index = Join-Path $datasets 'additional-sources'
New-Item -ItemType Directory -Path $index -Force | Out-Null
$sources = @(
    @{folder='ContextGuard'; repo='https://github.com/sunilgentyala/contextguard'; license='MIT'},
    @{folder='TRACE'; repo='https://github.com/calboreanu/TRACE'; license='Apache-2.0'}
)
$summaries = @()
$files = @()
foreach ($source in $sources) {
    $path = Join-Path $datasets $source.folder
    $commit = (& git -C $path rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0) { throw 'Cannot resolve source commit' }
    $tracked = @(& git -C $path ls-files)
    foreach ($relative in $tracked) {
        $file = Join-Path $path $relative
        if (Test-Path -LiteralPath $file -PathType Leaf) {
            $item = Get-Item -LiteralPath $file
            $files += [pscustomobject]@{source=$source.folder; commit=$commit; path=$relative; bytes=$item.Length; sha256=(Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()}
        }
    }
    $summaries += [pscustomobject]@{source=$source.folder; repository=$source.repo; commit=$commit; license=$source.license; tracked_files=$tracked.Count; execution='none; parsed as data only'}
}
$corpusPath = Join-Path $datasets 'ContextGuard/corpus/malicious_tools_corpus.json'
$corpus = Get-Content -LiteralPath $corpusPath -Raw -Encoding UTF8 | ConvertFrom-Json
$records = @($corpus.tools)
if ($records.Count -ne @($records.id | Select-Object -Unique).Count) { throw 'Duplicate corpus IDs' }
$normalized = @($records | ForEach-Object {
    [pscustomobject]@{
        sample_id=('contextguard:'+$_.id)
        source_id=$_.id
        category=$_.category
        publisher_label=$_.label
        review_status='pending_independent_review'
        split='unassigned'
        source_file='ContextGuard/corpus/malicious_tools_corpus.json'
        definition_json=($_.definition | ConvertTo-Json -Depth 100 -Compress)
        original_record_json=($_ | ConvertTo-Json -Depth 100 -Compress)
    }
})
$normalized | Export-Csv -LiteralPath (Join-Path $index 'contextguard_inventory.csv') -NoTypeInformation -Encoding UTF8
$files | Export-Csv -LiteralPath (Join-Path $index 'file_checksums.csv') -NoTypeInformation -Encoding UTF8
$report = [ordered]@{
    collected_on='2026-12-16'
    sources=$summaries
    contextguard=[ordered]@{records=$records.Count; categories=@($records | Group-Object category | ForEach-Object {[ordered]@{category=$_.Name; count=$_.Count}}); labels=@($records | Group-Object label | ForEach-Object {[ordered]@{label=$_.Name; count=$_.Count}}); status='handcrafted publisher corpus, not independently reviewed'; caution='7 supply-chain outcomes are simulated in upstream evaluator; 8 rug-pull cases require before/after handling, not flat text labels'}
    trace=[ordered]@{evidence_json_files=@($files | Where-Object {$_.source -eq 'TRACE' -and $_.path -like 'evidence/*.json'}).Count; evidence_jsonl_files=@($files | Where-Object {$_.source -eq 'TRACE' -and $_.path -like 'evidence/*.jsonl'}).Count; status='runtime evidence and fixtures; not added to labelled MCP server counts'; caution='Study run contains MISSING_EVIDENCE; external evaluation inputs may not be distributed'}
    checksum_scope='all tracked working-tree files, excludes nested .git metadata'
    existing_corpus_modified=$false
}
$report | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath (Join-Path $index 'collection_report.json') -Encoding UTF8
$report | ConvertTo-Json -Depth 12
