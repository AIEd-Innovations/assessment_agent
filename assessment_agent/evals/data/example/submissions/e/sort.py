import sys
nums = [int(x) for x in sys.stdin.read().split()]
print("Sorted:", " ".join(map(str, sorted(nums))))
