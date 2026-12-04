# OPS-269 / OPS-846: compose label that changes when either AEON review credential's
# ciphertext changes, so Compose remounts them without restarting AEON on unrelated
# switches. A pure function so tests evaluate it with synthetic files (T95).
appKey: webhookSecret:
"ops269.review-credentials="
+ builtins.hashString "sha256" (
  builtins.hashFile "sha256" appKey + builtins.hashFile "sha256" webhookSecret
)
