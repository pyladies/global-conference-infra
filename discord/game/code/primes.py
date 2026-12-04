# a: [2, 3, 5, 7, 9, 11]
## b: [2, 3, 5, 7, 11]
# c: [1, 2, 3, 5, 7, 11]
print([n for n in range(2, 12) if all(n % i for i in range(2, n))])
# source: https://ari24-cb24.github.io/tinier-py/
