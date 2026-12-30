import csv
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from supabase_service import supabase_service


def slug(value: str) -> str:
    return "-".join(value.lower().strip().split())


def main() -> int:
    csv_path = os.path.join(ROOT, "data", "karnataka_gram_panchayats.csv")
    client = supabase_service.admin_client()
    if client is None:
        print("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required.")
        print(f"No data was imported. Source: {csv_path}")
        return 2

    with open(csv_path, "r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        print(f"No rows found in {csv_path}")
        return 2

    required = {"lgd_code", "name", "district", "taluk"}
    if not required.issubset(set(rows[0])):
        print("CSV must contain lgd_code, name, district, and taluk.")
        return 2

    state_result = client.table("states").upsert(
        {"name": "Karnataka", "code": "KA", "active": True},
        on_conflict="name",
    ).execute()
    state = state_result.data[0]
    state_id = state["id"]

    districts = sorted({row["district"].strip() for row in rows})
    district_records = [
        {"name": name, "state_id": state_id, "active": True}
        for name in districts
    ]
    district_result = client.table("districts").upsert(
        district_records, on_conflict="state_id,name"
    ).execute()
    district_ids = {
        row["name"]: row["id"] for row in district_result.data
    }

    taluk_pairs = sorted({
        (row["district"].strip(), row["taluk"].strip())
        for row in rows
    })
    taluk_records = [
        {
            "name": taluk,
            "district_id": district_ids[district],
            "active": True,
        }
        for district, taluk in taluk_pairs
    ]
    taluk_result = client.table("taluks").upsert(
        taluk_records, on_conflict="district_id,name"
    ).execute()
    taluk_ids = {
        next(
            (key for key, value in district_ids.items() if value == row["district_id"]),
            None,
        ): row["id"]
        for row in taluk_result.data
    }
    # Fetch the relation explicitly so names from the return are unambiguous.
    taluk_query = client.table("taluks").select(
        "id,name,district_id,districts(name)"
    ).execute()
    taluk_ids = {}
    for row in taluk_query.data:
        district_name = row["districts"]["name"]
        taluk_ids[(district_name, row["name"])] = row["id"]

    gp_records = [
        {
            "taluk_id": taluk_ids[(row["district"].strip(), row["taluk"].strip())],
            "name": row["name"].strip(),
            "lgd_code": row["lgd_code"].strip(),
            "active": True,
        }
        for row in rows
    ]
    client.table("gram_panchayats").upsert(
        gp_records, on_conflict="lgd_code"
    ).execute()
    print(
        f"Imported {len(districts)} districts, {len(taluk_pairs)} taluks, "
        f"and {len(rows)} Gram Panchayats from {csv_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
