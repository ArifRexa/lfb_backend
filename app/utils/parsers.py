from rest_framework.parsers import JSONParser


class CloudEventsJSONParser(JSONParser):
    media_type = "application/cloudevents-batch+json"
