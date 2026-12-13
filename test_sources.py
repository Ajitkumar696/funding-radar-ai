import yaml

with open("config/sources.yaml", "r", encoding="utf-8") as file:
    data = yaml.safe_load(file)

for source in data["sources"]:
    if source["enabled"]:
        print(source["name"], source["url"])