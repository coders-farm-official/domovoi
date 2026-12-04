# A throwaway, low-write test Postgres in RAM, for running the tests
# (dev disk load, 2026-12-03: design-notes DEV-DISK-LOAD.md item 2).
# The Windows twin of scripts/dev/test-db.sh: read that file for why.
#
# EVERYTHING IN IT IS THROWN AWAY WHEN THE CONTAINER STOPS: `stop`, a
# `docker restart`, Docker or the computer restarting. Run `start` again
# and it comes back empty and is migrated again; databases you made in it
# by hand (a lane per worktree, say) must be made again.
#
#   .\scripts\dev\test-db.ps1 start     # start it, create + migrate domovoi_test, print the URL
#   .\scripts\dev\test-db.ps1 url       # print the TEST_DATABASE_URL to use
#   .\scripts\dev\test-db.ps1 stop      # remove it (its data goes with it)
#   .\scripts\dev\test-db.ps1 replace   # swap a durable test Postgres of this name for this one
#
# Then:  $env:TEST_DATABASE_URL = '...' ; pytest -n 2 ...
# Settings: the same DOMOVOI_TEST_DB_* environment variables as test-db.sh.
param([ValidateSet('start', 'url', 'stop', 'replace')][string]$Command = 'start')
# Continue, not Stop: Windows PowerShell 5.1 turns a native command's stderr
# (docker's "no such object") into an error even when redirected. Exit codes
# are checked instead, and a real failure throws.
$ErrorActionPreference = 'Continue'

function Get-Setting([string]$Name, [string]$Default) {
    $v = [Environment]::GetEnvironmentVariable($Name)
    if ([string]::IsNullOrWhiteSpace($v)) { return $Default } else { return $v }
}

$name = Get-Setting 'DOMOVOI_TEST_DB_NAME' 'domovoi-test-ramdb'
$port = Get-Setting 'DOMOVOI_TEST_DB_PORT' '6436'
$memory = Get-Setting 'DOMOVOI_TEST_DB_MEMORY' '3g'
$ramdisk = Get-Setting 'DOMOVOI_TEST_DB_RAMDISK' '2g'
$conns = Get-Setting 'DOMOVOI_TEST_DB_MAX_CONNECTIONS' '300'
$pgImage = 'postgres:16.15-trixie@sha256:ca0bd484cb98bf4b24eb1010e73fb3fcbd6714d240fbc1a10eea5b7dbecb641d'
$flywayImage = 'flyway/flyway:10.22.0@sha256:43592cc125eb0594d9b013e8dced2fa67d473c091abaa5dec03b22f49e682949'
$migrations = (Resolve-Path (Join-Path $PSScriptRoot '..\..\domovoi\db\migrations')).Path
$url = "postgresql+asyncpg://domovoi:domovoi@127.0.0.1:$port/domovoi_test"

if (@('5432', '6369', '6370', '6432', '11434') -contains $port) {
    throw "test-db: port $port belongs to a house or its database; pick another DOMOVOI_TEST_DB_PORT"
}

function Test-Running {
    $state = (& docker inspect -f '{{.State.Running}}' $name 2>$null)
    return ($LASTEXITCODE -eq 0 -and $state -eq 'true')
}

function Test-Ready {
    & docker exec $name pg_isready -h 127.0.0.1 -U domovoi -d domovoi_test *> $null
    return ($LASTEXITCODE -eq 0)
}

function Start-TestDb {
        if (Test-Running) {
            Write-Output "test-db: $name is already running"
        } else {
            & docker rm $name *> $null   # a stopped one of ours (only this name)
            & docker run -d --name $name --label org.domovoi.dev=test-db --memory $memory --shm-size 256m `
                --tmpfs "/var/lib/postgresql/data:rw,size=$ramdisk" `
                -p "127.0.0.1:${port}:5432" `
                -e POSTGRES_USER=domovoi -e POSTGRES_PASSWORD=domovoi -e POSTGRES_DB=domovoi_test `
                $pgImage `
                -c fsync=off -c synchronous_commit=off -c full_page_writes=off `
                -c wal_level=minimal -c max_wal_senders=0 -c "max_connections=$conns" | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "test-db: docker run failed" }
            for ($i = 0; $i -lt 60 -and -not (Test-Ready); $i++) { Start-Sleep -Seconds 1 }
            if (-not (Test-Ready)) { throw "test-db: $name didn't come up (docker logs $name)" }
        }
        # Migrate (Flyway, as the compose file's flyway-test), inside the
        # database container's network so no port mapping is involved.
        & docker run --rm --network "container:$name" -v "${migrations}:/flyway/sql:ro" $flywayImage `
            -url=jdbc:postgresql://127.0.0.1:5432/domovoi_test -user=domovoi -password=domovoi `
            -connectRetries=20 -q migrate
        if ($LASTEXITCODE -ne 0) { throw "test-db: the migration failed" }
        Write-Output "test-db: ready. Its data is in RAM and is THROWN AWAY when the container stops or restarts;"
        Write-Output "test-db: run '.\scripts\dev\test-db.ps1 start' again then (it comes back empty and is migrated again)."
        Write-Output "`$env:TEST_DATABASE_URL = '$url'"
}

# A durable test Postgres of this name (one on a Docker volume) swapped for
# this one: only while nothing is connected to it. Its anonymous volume is
# named, never removed here.
function Switch-TestDb {
    $vols = @()
    & docker inspect $name *> $null
    if ($LASTEXITCODE -eq 0) {
        if (Test-Running) {
            $sql = "SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()"
            $busy = (& docker exec $name psql -U domovoi -d postgres -Atc $sql 2>$null)
            if ($LASTEXITCODE -ne 0 -or "$busy".Trim() -ne '0') {
                throw "test-db: connection(s) to ${name}: a test run may be using it. Nothing changed; try again when it's done."
            }
        }
        $vols = @((& docker inspect -f '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{end}}{{end}}' $name) -split '\s+' |
            Where-Object { $_ })
        & docker rm -f $name *> $null
        if ($LASTEXITCODE -ne 0) { throw "test-db: couldn't remove the old $name" }
        Write-Output "test-db: removed the old $name"
    }
    Start-TestDb
    foreach ($v in $vols) {
        if ($v -match '^[0-9a-f]{64}$') {
            Write-Output "test-db: the old data is in anonymous volume $v; remove it with: docker volume rm $v"
        } else {
            Write-Output "test-db: the old $name used the named volume $v; it was left as it is"
        }
    }
}

switch ($Command) {
    'url' { Write-Output $url }
    'stop' {
        & docker rm -f $name *> $null
        if ($LASTEXITCODE -eq 0) { Write-Output "test-db: $name removed" } else { Write-Output "test-db: no $name" }
    }
    'start' { Start-TestDb }
    'replace' { Switch-TestDb }
}
