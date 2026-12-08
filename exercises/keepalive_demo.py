from http.client import HTTPConnection
from time import sleep

connection = HTTPConnection("127.0.0.1", 8092, timeout=3)
connection.request("GET", "/fast")
response = connection.getresponse()
print(response.read().decode("utf-8"))
sleep(12)
connection.close()