from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    postgres = db.schema_generator.DIALECT == "postgres"
    id_type = "SERIAL NOT NULL PRIMARY KEY" if postgres else "INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL"
    timestamp_type = "TIMESTAMPTZ" if postgres else "TIMESTAMP"
    return f"""
        CREATE TABLE IF NOT EXISTS "audit_log" (
    "id" {id_type},
    "created_at" {timestamp_type} NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "source" VARCHAR(8) NOT NULL,
    "actor" VARCHAR(255) NOT NULL,
    "action" VARCHAR(64) NOT NULL,
    "target" VARCHAR(255),
    "detail" TEXT
);
CREATE INDEX IF NOT EXISTS "idx_audit_log_created_277f5d" ON "audit_log" ("created_at");
CREATE INDEX IF NOT EXISTS "idx_audit_log_target_8d0080" ON "audit_log" ("target", "created_at");"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        DROP TABLE IF EXISTS "audit_log";"""


MODELS_STATE = (
    "eJztnetz2jgQwP8Vhk+5mbtMeORxmU5ngJCECzEdHm2nTccjbAU8MRK15aZcj//9JOOn/K"
    "hNDNiJv1yDpLWtn1falXat+1VdYBmq+nHrQ+8OrqqXlV9VBBaQ/sHV/FmpguXSLWcFBExV"
    "sylYKuKT1WiqEw1IhBY/AlWHtEiGuqQpS6JgREuRoaqsEEu0oYJmbpGBlO8GFAmeQTKHGq"
    "34+o0WK0iGP6Fu/1w+iY8KVGXfsyoyu7dZLpLV0izrIXJtNmR3m4oSVo0FchsvV2SOkdNa"
    "QYSVziCCGiCQXZ5oBnt89nRWR+0ebZ7UbbJ5RI+MDB+BoRJPdxMykDBi/OjT6GYHZ+wuf9"
    "VrzfPmReOseUGbmE/ilJyvN91z+74RNAkI4+rarAcEbFqYGF1u5r8Bcp050MLR2e05ePSR"
    "eXg2qjh6doGLz1WZjPgtwE9RhWhG5gza6WkMrY+tYee2NTyirf5gvcFUjTfqLVhV9U0dQ+"
    "oi1KGkQSLOgT5PQ5ITywboztXRh/OsmYDmWTMSJqvys1xCbaHoOn0qPcjyn9FACGfJiXEs"
    "ZUUilf8qqqIHRnhWSlp992ggidGsTA1FJQrSj9n93le3Zx3DlpFgV17o+nfVy/TovvWZx9"
    "3pD9omFayTmWZexbxAm2MPESMQMo+2MVYhQOHoPVIc9ikV2xVvR62zJtseDPo+su3emOM5"
    "uW93h0c1EzNtpBDonWpdnirQiWjoUBYBCUK9okSIsoDhVHlZXqMt4WP7jwScLWR7nHtjMI"
    "97993RuHX/wcf6qjXuspq6WbriSo/OOM12LlL51BvfVtjPypeB0OWV3Wk3/lJlzwQMgkWE"
    "n0Uge7ttF9tFa+ZsPD55zCYrmALp6RloshiowXUc1TZYtagv+BKAwMx8D4wme07L/7qCPx"
    "QJhnlmVk2sZya7bXLjmEUbxVDPrBC2MEPXIife2v4njD04a49Yk6BoLNnEmdLS8aJ7NHdp"
    "x+tB7J3+LP6AGnPCUrnBPqlSUR1FhWGuWDRHu/3eCDp/5hrjZriKzDCGbhB0kbEwgfbokw"
    "G0sZQ+sNwVfr9rkNWgbwTAVgXq3VxWTh5Qn/pEo/FlpfaAPvQEoXtF8T2g4aDfH0xoceMB"
    "tUaj3o1Z0awmexmbnYZG/fzM2WRgP+L2F0b3rX4/wvOlOMOm2ETM/RfYH/JaDPKJcCcMPg"
    "km82H3pjcad4c294kg9IQbk3t3OBwMKfQHdN0TeqNb1uSUSYy6w4/sx9kD6rSETrfPfpw/"
    "IOadmi/tYu/vaalh5iOHLLUjt868Ilu9lwNM1plsoXHareJZkNoY/ozA5pUpiI2LW711P4"
    "/jtx+cxVt/INzYzfk9ibBJA8IQ76GtzCIV0idWLI38u15vNM7rJ42zi9Pm+fnpxYmjmsGq"
    "OB1t926YmvoQR+itskzjVHhECqK1fpeilsSjqEU7FLWAP2ER+XG2BcaNUCFBNk8SgGyeRI"
    "JkVX6QwCBzkeCnsPEeTdIvVUiUjXoClI16JEpWxaHUdWWGoCzq+JE8Aw2KqaJhUeLFmkwz"
    "M+9U9+T0EDmp/bms+YKnGQjR+22piRHSb0gRA1vOMaM8CPYaa5C2uYOrwPKKY2htII88l8"
    "odz7WtHnap+xQaeHa2miPnL9pd2km42a4adccVYdLvV2PVtUS6QRoxEBMQtefBDEjeei6V"
    "v5kzKUrOMPgQdlqjTuuqW13vLLDkvhgCZiHr/HuAVmPM/pvwpYzBLI+xmJi3YT64yEXOrG"
    "5oUGWdcGo3wbINJ6yZhJ/MpCiGz3qDDnurZiNjVZK5ho3Z3FNucw998bRcDKBcx0YDnVER"
    "Eg/0jpjoiKB3iOYnJlgma/0+Wct8mWmWS45Ama7l2nw6LtMGqbwybxxliqQIl7l3XvXv7F"
    "mC13dDNhWHIw5kO+QPdpT9WWdmv21XLAsjnsJHzb0l9/aFN+cSXiypUk0VVSGrEKPOube8"
    "ZedcN49tdwQDd0hk5h3NiLTyQ6yq2CBhRt6uirXxmqdRaeILZOIlDZoqnD5l0C+ZQcLgIW"
    "wW7YM8QOrKHiTRKPOUQWjpWCCB0Ot2lKlbL3Xc9poRs10WeCFSYpaAJRaH+GJxyW+uUJn2"
    "xqW9GRJ1bXXKykAhk3ak0QvI7S9mcHJo++cZ1EBRDdORSkcvIPcm6bHJgllz6uqlSeLhxd"
    "5QgMU3crcKUmURnEqgdzn0W2OCU4cJoOwfY9Jd/7jAye53/WOXlg7fkLWll3304tL7ssvV"
    "Zd5G6Z/FWF0ewHy83sWloSlpVkZW8ze+k+1zBZR/wz4Hisk7tSUKlumz55zTtB/FZ/s1/K"
    "tQzS2+qXrpB1WvE6SyoA6R+Ii1RZj5S/RdCn+JQy46q6NPE/PDlGFr0rms1KpppoEsvh6x"
    "PoyyFpIpHLKg4P44eg5qmGGsw6lCjuXpseX/vlPBYiqD9y85tmEnK60kQVYnD26/0db8ZL"
    "GFpvaVMNxw4AspeCKP+TMgu4/AB6PJL4vCvyS/MW9ReG9f+Ci8P3PBH4HnQux8BJ7bRsku"
    "Ap8g0Y6lCIZskViZg9G7I8RqUG6MZOkelseg5dG9TuGnZDYNRxr01BPw9glleZt+3Z7wk6"
    "+T9u2fd31Jy/ys6+Y6vzCd+fd5ThPdnN8Cs6xZHjvNGnaLg8yz7O5p5wyvTHnCUcREzDaA"
    "qPoun1Olevil3vik/CrOU/z67QVL8BiO5cmJBTg5UdcxNUAQkdCFVsxZUpxcJrlzRTxSdX"
    "9+Wax1b0FNkeZh9t2qibXwwG1TrqWyVLgdr6XKgEVGxpsNjRQQrebFBFg7SXLCCG0VfVbL"
    "SeCMEXpHAsPSCqM9H4/I/r2eTBaNO/V68mJYDFkhfRy6QefUxRsX1so+kWun9uUrvalGa9"
    "mNPFk030q7k7HdyVFy0wHyO19vcpOODU1KtdPiShTTGF4kMIUXkYbwIuBHSARrqTwJW6CY"
    "+HbjjEkkpVPrShQTY/b/dw/XECZl6EqU38G5ARAClJBjIKJPH3UlCkIxznpldfboQV3Z9f"
    "+2wIFm"
)
