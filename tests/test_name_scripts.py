"""Checks that text glued to an address path is hidden whichever script it ends in."""
import clean


def test_glued_script_ends():
    for address, site in (("修复网站.com/abc", "修复网站.com"), ("https://example.com/KEY", "example.com")):
        for glued in ("カタひら然后", "然后ひらカタ", "然后カタひら"):
            got = clean._headline(f"Open {address}{glued} now")
            assert got == f"Open {site} now", (address, glued, got)
