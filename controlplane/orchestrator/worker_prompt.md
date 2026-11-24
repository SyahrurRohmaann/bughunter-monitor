# Worker Prompt — Control Plane

Target: {target}

Scope host (in_scope_hosts):
{scope}

Area yang harus diuji:
{areas}

## Instruksi

- Jalankan toolchain deterministik (nuclei, katana, httpx, naabu, bbot) hanya
  terhadap host di scope di atas. Pelanggaran scope = exit 20.
- Laporkan area temuan lewat API. Butuh persetujuan manusia? Buat gate lalu exit 10.
- Kirim heartbeat tiap 60 dtk. Jangan pernah mencatat rahasia ke log.
- Exit 0 bila semua area closed; 30 bila gateway sementara gagal.
