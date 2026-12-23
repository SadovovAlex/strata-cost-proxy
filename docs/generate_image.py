"""Renders docs/dashboard.html into docs/dashboard.png via headless Chrome."""
import pathlib

from selenium import webdriver
from selenium.webdriver.chrome.options import Options

root = pathlib.Path(__file__).resolve().parent
opts = Options()
opts.add_argument("--headless=new")
opts.add_argument("--disable-gpu")
opts.add_argument("--hide-scrollbars")
opts.add_argument("--window-size=1030,1050")

driver = webdriver.Chrome(options=opts)
try:
    driver.get(root.joinpath("dashboard.html").as_uri())
    driver.save_screenshot(str(root / "dashboard.png"))
finally:
    driver.quit()
