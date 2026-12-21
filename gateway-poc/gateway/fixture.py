"""One synthetic subscriber and four local bearer fixtures. No network OAuth exchange."""
GRANTS = {
    "location": {"location-retrieval:read"},
    "kyc": {"kyc-fill-in:name", "kyc-fill-in:address"},
}
TOKENS = {
    frozenset(): "poc-subject-01-empty",
    frozenset({"location"}): "poc-subject-01-location",
    frozenset({"kyc"}): "poc-subject-01-identity",
    frozenset(GRANTS): "poc-subject-01-both",
}

TOKEN_SCOPES = {
    f"Bearer {token}": set().union(*(GRANTS[grant] for grant in grants))
    for grants, token in TOKENS.items()
}
PROFILE = {"name": "検証 花子", "address": "大阪府架空市テスト町1-1"}
AREA = {
    "areaType": "CIRCLE",
    "center": {"latitude": 34.7025, "longitude": 135.4959},
    "radius": 300,
}
