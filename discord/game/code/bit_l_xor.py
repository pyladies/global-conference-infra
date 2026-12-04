# a: 29
## b: 26
# c: 255
def bitLXor(a, b):
    l = int.bit_length
    a, b = sorted([a, b], key=l)
    return a << l(b) - l(a) ^ b

print(bitLXor(2018, 255))
# source: Golfing talk slides (solution by paul_f10)
