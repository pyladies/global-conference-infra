# a: [1, 0, [5], (4, 2)]
## b: [1, [5], (4, 2)]
# c: [1, [5], [], (4, 2)]
L = ["", 1, 0, [5], [], None, (), (4, 2)]
print([x for x in L if x])
# source: Golfing talk slides
