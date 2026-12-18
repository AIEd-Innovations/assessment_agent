import sys
n = [int(x) for x in sys.stdin.read().split()]
def qs(a):
    if len(a) < 2:
        return a
    p = a[0]
    return qs([x for x in a[1:] if x < p]) + [p] + qs([x for x in a[1:] if x >= p])
print(" ".join(map(str, qs(n))))
