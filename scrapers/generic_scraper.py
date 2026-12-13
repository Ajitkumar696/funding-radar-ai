
import requests
import yaml


def load_sources():
    with open("config/sources.yaml", "r", encoding="utf-8") as file:
        data = yaml.safe_load(file)

    return data["sources"]


def scrape_website(source):
    name = source["name"]
    url = source["url"]

    print(f"\nScraping: {name}")

    try:
        response = requests.get(url, timeout=20)

        print("Status:", response.status_code)
        print("Final URL:", response.url)
        print("Content length:", len(response.text))

    except requests.RequestException as error:
        print("Scraping failed:", error)


def main():
    sources = load_sources()

    for source in sources:
        if source["enabled"]:
            scrape_website(source)


if __name__ == "__main__":
    main()
