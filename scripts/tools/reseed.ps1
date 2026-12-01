# Back up the database, re-seed the reference data, then check and evaluate.
#
# RUN FROM THE PROJECT ROOT:
#     powershell -ExecutionPolicy Bypass -File scripts\tools\reseed.ps1
#
# STEPS (each stops the script if it fails):
#   a. pg_dump the database to backups\backup_before_reseed_<stamp>.dump
#   b. python -m scripts.pipeline.seed_reference_data
#   c. checks: active species count, and tree_id 66 = Bagras
#   d. python -m scripts.tools.eval_split, then scripts.tools.species_coverage
#   e. everything is printed AND saved to backups\logs\reseed_log_<stamp>.txt
#
# PASSWORD (optional pgpass.conf)
#   This file holds no password. pg_dump will ask for the postgres
#   password when it runs. To skip the prompt, create
#       %APPDATA%\postgresql\pgpass.conf
#   with one line:
#       localhost:5432:punoobservation:postgres:YOUR_PASSWORD
#   Keep that file private; never commit it.
#
# The .dump and the log are in .gitignore. The dump holds user data.

$ErrorActionPreference = 'Continue'

$Stamp  = Get-Date -Format 'yyyyMMdd_HHmm'
New-Item -ItemType Directory -Force 'backups\logs' | Out-Null
$Dump   = "backups\backup_before_reseed_$Stamp.dump"
$Log    = "backups\logs\reseed_log_$Stamp.txt"
$Python = '.venv\Scripts\python.exe'
$DbName = 'punoobservation'
$DbUser = 'postgres'
$DbHost = 'localhost'

function Write-Log([string]$Text) {
    Write-Host $Text
    Add-Content -Path $Log -Value $Text -Encoding utf8
}

# Runs a native command, prints its output and appends it to the log.
# Returns the command's exit code.
function Invoke-Logged([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $Log -Append | Out-Host
    return $LASTEXITCODE
}

if (-not (Test-Path $Python)) {
    Write-Host "Cannot find $Python. Run this from the project root." -ForegroundColor Red
    exit 1
}

Write-Log "=== Re-seed run $Stamp ==="

# ---------------------------------------------------------------- a. backup
Write-Log ""
Write-Log "--- a. Backup: $Dump ---"
if (-not (Get-Command pg_dump -ErrorAction SilentlyContinue)) {
    Write-Log "STOP: pg_dump is not on PATH. Add PostgreSQL's bin folder to PATH. Nothing was changed."
    exit 1
}
# Not piped, so the password prompt (if any) works normally.
& pg_dump -U $DbUser -h $DbHost -d $DbName -Fc -f $Dump
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $Dump) -or (Get-Item $Dump).Length -eq 0) {
    Write-Log "STOP: pg_dump failed (exit $LASTEXITCODE). The database was NOT re-seeded."
    exit 1
}
Write-Log ("Backup OK: {0} ({1:N0} bytes)" -f $Dump, (Get-Item $Dump).Length)

$Restore = "pg_restore -U $DbUser -h $DbHost -d $DbName --clean --if-exists `"$Dump`""

# ---------------------------------------------------------------- b. re-seed
Write-Log ""
Write-Log "--- b. Re-seed ---"
$code = Invoke-Logged $Python @('-m', 'scripts.pipeline.seed_reference_data')
if ($code -ne 0) {
    Write-Log "STOP: re-seed failed (exit $code)."
    Write-Log "To put the database back as it was, run:"
    Write-Log "    $Restore"
    exit 1
}

# ---------------------------------------------------------------- c. checks
Write-Log ""
Write-Log "--- c. Checks ---"
$check = @'
import sys
import scripts
from scripts.common import app_context
from app.extensions import db
from app.models import TreeSpecie
ok = True
with app_context():
    n = TreeSpecie.query.filter_by(is_reference=True).count()
    print(f"Active species: {n} (expect 58)")
    if n != 58:
        print("WARNING: active species count is not 58")
        ok = False
    t = db.session.get(TreeSpecie, 66)
    if t is None:
        print("WARNING: tree_id 66 not found")
        ok = False
    else:
        print(f"tree_id 66: {t.specie_name} / {t.scientific_name} / is_reference={t.is_reference}")
        if not (t.specie_name == "Bagras"
                and t.scientific_name == "Eucalyptus deglupta"
                and t.is_reference):
            print("WARNING: tree_id 66 is not Bagras / Eucalyptus deglupta / active")
            ok = False
print("Checks: OK" if ok else "Checks: WARNINGS above")
sys.exit(0 if ok else 2)
'@
$tmp = Join-Path $env:TEMP "reseed_check_$Stamp.py"
Set-Content -Path $tmp -Value $check -Encoding utf8
$env:PYTHONPATH = (Get-Location).Path
$code = Invoke-Logged $Python @($tmp)
Remove-Item $tmp -ErrorAction SilentlyContinue
if ($code -eq 2) {
    Write-Log "Continuing despite warnings; read them before trusting the results."
} elseif ($code -ne 0) {
    Write-Log "STOP: the check script itself failed (exit $code)."
    Write-Log "If the re-seed looks wrong, restore with:"
    Write-Log "    $Restore"
    exit 1
}

# ---------------------------------------------------------------- d. evaluation
Write-Log ""
Write-Log "--- d1. Metrics (eval_split) ---"
$code = Invoke-Logged $Python @('-m', 'scripts.tools.eval_split')
if ($code -ne 0) { Write-Log "STOP: eval_split failed (exit $code)."; exit 1 }

Write-Log ""
Write-Log "--- d2. Coverage (species_coverage) ---"
$code = Invoke-Logged $Python @('-m', 'scripts.tools.species_coverage')
if ($code -ne 0) { Write-Log "STOP: species_coverage failed (exit $code)."; exit 1 }

Write-Log ""
Write-Log "=== Done. Backup: $Dump  Log: $Log ==="
Write-Log "To undo the re-seed:  $Restore"
