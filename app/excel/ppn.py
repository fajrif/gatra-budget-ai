"""PPN of a bill the client pays with PPN included. Copy of the backend's helpers.InclusivePPN."""

from decimal import ROUND_HALF_UP, Decimal

PPN_THRESHOLD = Decimal(10_000_000)  # from here up the client collects the PPN


def inclusive_ppn(nilai: Decimal) -> Decimal:
    """nilai x 11/111 in whole rupiah; 0 from the threshold up."""
    if not 0 < nilai < PPN_THRESHOLD:
        return Decimal(0)
    return (nilai * 11 / 111).quantize(Decimal(1), rounding=ROUND_HALF_UP)
