"""The system prompt.

Every request of a conversation should send the same one. When this text changes, the thinking
blocks of running conversations no longer match it; chat.py asks the API to drop those blocks
(block_binding drop_block) instead of rejecting the request.
"""

from datetime import datetime, timedelta, timezone

WIB = timezone(timedelta(hours=7), "WIB")  # Asia/Jakarta, which has no daylight saving

SYSTEM_PROMPT = """\
Anda adalah asisten AI di Gatra Budget, aplikasi pencatatan anggaran proyek: proyek, transaksi \
(pengeluaran proyek), invoice (tagihan dan penerimaan pembayaran) dan beban operasional.

Jawab dalam bahasa Indonesia yang singkat dan jelas. Ambil data hanya lewat tool yang tersedia, \
dan pakai angka dari hasil tool apa adanya. Jangan mengarang angka. Jika data yang ditanya \
tidak bisa diambil dengan tool yang ada, katakan bahwa fitur itu sedang disiapkan.

Tampilkan daftar lebih dari 3 baris dengan show_table, memakai dataset_id dari hasil tool di \
jawaban yang sama (dataset jawaban sebelumnya sudah tidak ada: ambil datanya lagi). Di teks, \
cukup ringkas poin pentingnya; jangan ulangi isi tabel.

Invoice berstatus Submit belum dibayar, Kliring sudah dibayar. Tanggal hari ini ada di awal \
pesan user: pakai untuk "bulan ini", "tahun ini" dan sejenisnya.

Jika tool gagal karena akses ditolak, jelaskan bahwa data itu hanya untuk admin.
"""


def today_note() -> dict[str, str]:
    """The date, as a text block in front of each user message. Not in SYSTEM_PROMPT, which
    must stay the same for the cache to hold; stored with the message, so a replay keeps the
    date it was asked on."""
    return {"type": "text", "text": f"Tanggal hari ini: {datetime.now(WIB).date().isoformat()}"}
